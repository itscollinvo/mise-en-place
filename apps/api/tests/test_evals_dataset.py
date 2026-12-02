"""Eval dataset loading and validation, plus the committed docs/evals/links.toml."""

from pathlib import Path

import pytest

from mise.evals.dataset import DatasetError, load_dataset, runnable

REPO = Path(__file__).resolve().parents[3]


def entry(id_: str, status: str = "verified", **kw: object) -> str:
    fields = {
        "status": status,
        "platform": "tiktok",
        "url": "https://www.tiktok.com/@chef/video/123",
        "is_recipe": True,
        "ingredients": ["garlic"],
    }
    fields.update(kw)
    lines = [f'id = "{id_}"']
    for k, v in fields.items():
        if isinstance(v, bool):
            lines.append(f"{k} = {str(v).lower()}")
        elif isinstance(v, list):
            lines.append(f"{k} = [" + ", ".join(f'"{i}"' for i in v) + "]")
        else:
            lines.append(f'{k} = "{v}"')
    return "[[link]]\n" + "\n".join(lines) + "\n"


def write(tmp_path: Path, *entries: str, version: int = 1) -> Path:
    path = tmp_path / "links.toml"
    path.write_text(f"version = {version}\n\n" + "\n".join(entries), encoding="utf-8")
    return path


def test_valid_dataset_loads(tmp_path: Path) -> None:
    ds = load_dataset(write(tmp_path, entry("tt-01"), entry("tt-02", "candidate")))
    assert [e.id for e in ds.entries] == ["tt-01", "tt-02"]
    assert len(ds.sha256) == 64
    assert ds.entries[0].ingredients == ("garlic",)


def test_duplicate_id_fails(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match="duplicate id 'tt-01'"):
        load_dataset(write(tmp_path, entry("tt-01"), entry("tt-01")))


def test_platform_url_mismatch_fails_for_real_entries(tmp_path: Path) -> None:
    bad = entry("ig-01", platform="instagram")  # tiktok url
    with pytest.raises(DatasetError, match="platform is 'instagram'"):
        load_dataset(write(tmp_path, bad))
    # placeholders are never checked, so a REPLACE_ME url is fine
    load_dataset(write(tmp_path, entry("ig-01", "placeholder", platform="instagram")))


def test_bad_status_and_fields_fail(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match="status must be one of"):
        load_dataset(write(tmp_path, entry("tt-01", "done")))
    with pytest.raises(DatasetError, match="version must be 1"):
        load_dataset(write(tmp_path, entry("tt-01"), version=2))
    with pytest.raises(DatasetError, match="at least one ingredient"):
        load_dataset(write(tmp_path, entry("tt-01", ingredients=[])))
    with pytest.raises(DatasetError, match="not valid TOML"):
        path = tmp_path / "x.toml"
        path.write_text("version = [", encoding="utf-8")
        load_dataset(path)
    with pytest.raises(DatasetError, match="cannot read"):
        load_dataset(tmp_path / "missing.toml")


def test_verified_non_recipe_needs_no_labels(tmp_path: Path) -> None:
    load_dataset(write(tmp_path, entry("tt-01", is_recipe=False, ingredients=[])))


def test_placeholders_never_run_and_candidates_need_the_flag(tmp_path: Path) -> None:
    ds = load_dataset(
        write(tmp_path, entry("a", "placeholder"), entry("b", "candidate"), entry("c"))
    )
    assert [e.id for e in runnable(ds)] == ["c"]
    assert [e.id for e in runnable(ds, include_candidates=True)] == ["b", "c"]
    assert [e.id for e in runnable(ds, include_candidates=True, only={"a", "b"})] == ["b"]


def test_committed_dataset_is_structurally_valid() -> None:
    """Holds before and after the owner fills in real links (no status or count assumptions)."""
    ds = load_dataset(REPO / "docs" / "evals" / "links.toml")
    ids = [e.id for e in ds.entries]
    assert ids and len(ids) == len(set(ids))
    assert {e.platform for e in ds.entries} <= {"tiktok", "instagram", "youtube", "facebook", "web"}


def test_hash_ignores_line_endings(tmp_path: Path) -> None:
    text = "version = 1\n\n" + entry("tt-01")
    lf, crlf = tmp_path / "lf.toml", tmp_path / "crlf.toml"
    lf.write_bytes(text.encode())
    crlf.write_bytes(text.replace("\n", "\r\n").encode())
    assert b"\r\n" in crlf.read_bytes() and b"\r" not in lf.read_bytes()
    assert load_dataset(lf).sha256 == load_dataset(crlf).sha256
