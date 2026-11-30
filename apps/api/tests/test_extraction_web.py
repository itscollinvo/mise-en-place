"""Web import: fetcher (httpx MockTransport, no network), JSON-LD parser, page text cleaner."""

import asyncio
from pathlib import Path

import httpx
import pytest

from import_fakes import public_dns
from mise.extraction import jsonld, pagetext, web
from mise.extraction.errors import SourceError
from mise.jobs.errors import TransientJobError

FIXTURES = Path(__file__).parent / "fixtures" / "web"
HTML = {"content-type": "text/html; charset=utf-8"}
URL = "https://recipes.example/lemon-chicken"


def page(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fetch(handler: httpx.MockTransport | None, url: str = URL, resolver=public_dns) -> str:  # type: ignore[no-untyped-def]
    return asyncio.run(web.fetch_page(url, resolver, transport=handler))


def transport(fn) -> httpx.MockTransport:  # type: ignore[no-untyped-def]
    return httpx.MockTransport(fn)


# --- fetcher ------------------------------------------------------------------------------


def test_fetches_html_with_a_generic_user_agent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers=HTML, text="<html>ok</html>")

    assert fetch(transport(handler)) == "<html>ok</html>"
    assert seen[0].headers["user-agent"] == "MisePlanner/0.1 (+recipe import)"
    assert "cookie" not in seen[0].headers


def test_connects_to_verified_addresses_and_preserves_site_identity() -> None:
    resolved: list[str] = []
    requests: list[httpx.Request] = []

    async def resolve(host: str) -> list[str]:
        resolved.append(host)
        return {
            "recipes.example": ["93.184.216.34", "2606:4700::1111"],
            "publisher.example": ["8.8.8.8"],
        }[host]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "93.184.216.34":
            raise httpx.ConnectError("address unreachable", request=request)
        if request.url.host == "2606:4700::1111":
            return httpx.Response(
                302,
                headers={
                    "location": "https://publisher.example/recipe",
                    "set-cookie": "session=1; Domain=publisher.example",
                },
            )
        return httpx.Response(200, headers=HTML, text="done")

    assert fetch(transport(handler), resolver=resolve) == "done"
    assert resolved == ["recipes.example", "publisher.example"]
    assert [request.url.host for request in requests] == [
        "93.184.216.34",
        "2606:4700::1111",
        "8.8.8.8",
    ]
    expected = ["recipes.example", "recipes.example", "publisher.example"]
    assert [request.headers["host"] for request in requests] == expected
    assert [request.extensions["sni_hostname"] for request in requests] == expected
    assert all("cookie" not in request.headers for request in requests)


def test_follows_up_to_three_redirects() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        n = int(request.url.path.removeprefix("/r") or 0)
        if n < 3:
            return httpx.Response(302, headers={"location": f"/r{n + 1}"})
        return httpx.Response(200, headers=HTML, text="done")

    assert fetch(transport(handler), "https://recipes.example/r0") == "done"


def test_a_fourth_redirect_fails() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        n = int(request.url.path.removeprefix("/r") or 0)
        return httpx.Response(302, headers={"location": f"/r{n + 1}"})

    with pytest.raises(SourceError) as exc:
        fetch(transport(handler), "https://recipes.example/r0")
    assert exc.value.code == "FETCH_FAILED"


@pytest.mark.parametrize(
    "target",
    ["http://evil.example/x", "http://169.254.169.254/latest", "http://localhost/admin"],
)
def test_redirect_to_a_private_address_is_refused(target: str) -> None:
    calls: list[httpx.Request] = []

    async def resolver(host: str) -> list[str]:
        return ["10.0.0.7"] if host == "evil.example" else ["93.184.216.34"]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"location": target})

    with pytest.raises(SourceError) as exc:
        fetch(transport(handler), resolver=resolver)
    assert exc.value.code == "UNSUPPORTED_URL"
    assert [call.headers["host"] for call in calls] == ["recipes.example"]


def test_redirect_to_another_scheme_or_port_is_refused() -> None:
    for target in ("ftp://recipes.example/x", "https://recipes.example:8443/x"):

        def handler(request: httpx.Request, target: str = target) -> httpx.Response:
            return httpx.Response(302, headers={"location": target})

        with pytest.raises(SourceError) as exc:
            fetch(transport(handler))
        assert exc.value.code == "UNSUPPORTED_URL"


def test_first_url_is_checked_too() -> None:
    async def private(host: str) -> list[str]:
        return ["192.168.1.5"]

    with pytest.raises(SourceError) as exc:
        fetch(transport(lambda r: httpx.Response(200, headers=HTML)), resolver=private)
    assert exc.value.code == "UNSUPPORTED_URL"


def test_body_over_5_mb_is_refused() -> None:
    big = b"a" * (web.MAX_BYTES + 1)
    with pytest.raises(SourceError) as exc:
        fetch(transport(lambda r: httpx.Response(200, headers=HTML, content=big)))
    assert exc.value.code == "FETCH_FAILED" and "too large" in str(exc.value)


def test_body_at_the_cap_is_accepted() -> None:
    body = b"a" * web.MAX_BYTES
    out = fetch(transport(lambda r: httpx.Response(200, headers=HTML, content=body)))
    assert len(out) == web.MAX_BYTES


def test_streamed_body_over_the_cap_is_cut_off_without_content_length() -> None:
    async def chunks():  # type: ignore[no-untyped-def]
        for _ in range(6):
            yield b"a" * (1024 * 1024)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=HTML, content=chunks())

    with pytest.raises(SourceError) as exc:
        fetch(transport(handler))
    assert "too large" in str(exc.value)


def test_declared_size_over_the_cap_is_refused_early() -> None:
    headers = {**HTML, "content-length": str(web.MAX_BYTES + 1)}
    with pytest.raises(SourceError):
        fetch(transport(lambda r: httpx.Response(200, headers=headers, content=b"x")))


@pytest.mark.parametrize("ctype", ["application/json", "application/pdf", "image/png", ""])
def test_non_html_content_type_is_refused(ctype: str) -> None:
    headers = {"content-type": ctype} if ctype else {}
    with pytest.raises(SourceError) as exc:
        fetch(transport(lambda r: httpx.Response(200, headers=headers, content=b"{}")))
    assert exc.value.code == "FETCH_FAILED" and "not a web page" in str(exc.value)


@pytest.mark.parametrize("status", [404, 410, 403, 401])
def test_4xx_is_permanent(status: int) -> None:
    with pytest.raises(SourceError) as exc:
        fetch(transport(lambda r: httpx.Response(status, headers=HTML)))
    assert exc.value.code == "FETCH_FAILED"


@pytest.mark.parametrize("status", [429, 500, 502, 503, 408])
def test_429_5xx_and_408_are_transient(status: int) -> None:
    with pytest.raises(TransientJobError):
        fetch(transport(lambda r: httpx.Response(status, headers=HTML)))


def test_network_errors_are_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    with pytest.raises(TransientJobError):
        fetch(transport(handler))


def test_charset_from_the_header_is_used() -> None:
    headers = {"content-type": "text/html; charset=iso-8859-1"}
    body = "café".encode("latin-1")
    assert fetch(transport(lambda r: httpx.Response(200, headers=headers, content=body))) == "café"


# --- JSON-LD ------------------------------------------------------------------------------


def test_bare_object() -> None:
    r = jsonld.recipe_from_html(page("bare_object.html"))
    assert r is not None and jsonld.is_complete(r)
    assert r["title"] == "Lemon Garlic Chicken"
    assert r["author_handle"] == "Jordan Sample"
    assert r["servings"] == 4 and r["cuisine"] == "mediterranean"
    assert r["cook_minutes"] == 45  # totalTime wins over cookTime
    first = r["ingredients"][0]
    assert (first["qty"], first["unit"], first["name"]) == (1.5, "lb", "chicken thighs")
    assert first["raw_text"] == "1 1/2 lb chicken thighs"
    garlic = r["ingredients"][2]
    assert (garlic["qty"], garlic["unit"], garlic["name"], garlic["prep_note"]) == (
        3, "clove", "garlic", "minced",
    )  # fmt: skip
    salt = r["ingredients"][4]
    assert (salt["qty"], salt["unit"], salt["name"]) == (None, None, "Salt and pepper")
    assert [s["text"] for s in r["steps"]] == [
        "Heat the oven to 425F.",
        "Toss the chicken with oil, garlic and lemon.",
        "Roast for 30 minutes.",
    ]


def test_list_picks_the_recipe_among_other_types() -> None:
    r = jsonld.recipe_from_html(page("list.html"))
    assert r is not None
    assert r["title"] == "Weeknight Dal & Rice"
    assert r["servings"] == 6 and r["cuisine"] == "indian"
    assert r["cook_minutes"] == 65  # no totalTime: cookTime PT1H5M
    assert r["author_handle"] == "Priya Example"
    assert len(r["ingredients"]) == 4 and len(r["steps"]) == 3


def test_graph_with_howto_sections() -> None:
    r = jsonld.recipe_from_html(page("graph.html"))
    assert r is not None and jsonld.is_complete(r)
    assert r["title"] == "Sheet Pan Gnocchi" and r["servings"] == 4
    assert r["cuisine"] == "italian" and r["cook_minutes"] == 25
    assert r["ingredients"][3]["qty"] == 0.25 and r["ingredients"][3]["unit"] == "cup"
    assert [s["text"] for s in r["steps"]] == [
        "Heat the oven to 450F.",
        "Toss everything on a sheet pan.",
        "Roast 20 minutes, then top with parmesan.",
    ]


def test_howto_step_objects_and_an_invalid_block_before_them() -> None:
    r = jsonld.recipe_from_html(page("howto_steps.html"))
    assert r is not None and jsonld.is_complete(r)
    assert [s["text"] for s in r["steps"]] == [
        "Warm the beans in a pan.",
        "Fill the tortillas with beans, avocado and salsa.",
    ]
    assert r["servings"] == 8 and r["cuisine"] == "mexican"
    assert r["author_handle"] is None  # not on the page, not invented
    salsa = r["ingredients"][3]
    assert (salsa["qty"], salsa["unit"], salsa["name"]) == (0.5, "cup", "salsa")
    can = r["ingredients"][0]
    assert (can["qty"], can["unit"], can["name"]) == (1, "can", "black beans")


def test_page_without_json_ld_has_no_recipe() -> None:
    assert jsonld.recipe_from_html(page("no_jsonld.html")) is None


def test_only_the_first_recipe_is_used() -> None:
    blocks = [
        {"@type": "Recipe", "name": "First"},
        {"@type": "Recipe", "name": "Second"},
    ]
    node = jsonld.find_recipe(blocks)
    assert node is not None and node["name"] == "First"


def test_unknown_cuisine_and_odd_values_stay_empty() -> None:
    r = jsonld.recipe_fields(
        {
            "@type": "Recipe",
            "name": "X",
            "recipeCuisine": "Fusion",
            "recipeYield": "serves a crowd",
            "totalTime": "soon",
            "author": 7,
        }
    )
    assert r["cuisine"] is None and r["servings"] is None
    assert r["cook_minutes"] is None and r["author_handle"] is None
    assert r["ingredients"] == [] and r["steps"] == []
    assert not jsonld.is_complete(r)
    assert r["missing"] == ["ingredients", "steps"]


@pytest.mark.parametrize(
    ("iso", "minutes"),
    [("PT30M", 30), ("PT1H", 60), ("PT1H30M", 90), ("PT0M", None), ("PT90S", 2), ("", None)],
)
def test_iso_durations(iso: str, minutes: int | None) -> None:
    assert jsonld.parse_minutes(iso) == minutes


def test_servings_takes_the_first_integer() -> None:
    assert jsonld.parse_servings("Serves 6 people") == 6
    assert jsonld.parse_servings(["4", "4 servings"]) == 4
    assert jsonld.parse_servings(12) == 12
    assert jsonld.parse_servings(None) is None


def test_ingredient_line_parsing() -> None:
    p = jsonld.parse_ingredient("½ cup of sugar (optional)")
    assert (p["qty"], p["unit"], p["name"], p["optional"]) == (0.5, "cup", "sugar (optional)", True)
    p = jsonld.parse_ingredient("2 large eggs")
    assert (p["qty"], p["unit"], p["name"]) == (2, None, "large eggs")
    p = jsonld.parse_ingredient("fresh basil, to taste")
    assert (p["qty"], p["name"], p["prep_note"]) == (None, "fresh basil", "to taste")


# --- page text ----------------------------------------------------------------------------


def test_page_text_strips_chrome_and_scripts() -> None:
    title, text = pagetext.page_text(page("no_jsonld.html"))
    assert title == "Grandma's Oat Pancakes"
    for junk in ("SCRIPTJUNK", "FOOTERJUNK", "Sample Blog Header", "All Recipes", "font-family"):
        assert junk not in text
    assert "1 cup rolled oats" in text and "Blend the oats" in text
    assert "  " not in text and "\n\n" not in text


def test_page_text_is_cut_to_6000_characters() -> None:
    body = "<p>" + ("word " * 5000) + "</p>"
    _, text = pagetext.page_text(f"<html><body>{body}</body></html>")
    assert len(text) == pagetext.MAX_PAGE_CHARS == 6000


def test_page_text_survives_broken_markup() -> None:
    _, text = pagetext.page_text("<div><p>2 eggs<li>1 cup flour</div></span><nav>menu")
    assert "2 eggs" in text and "1 cup flour" in text and "menu" not in text
