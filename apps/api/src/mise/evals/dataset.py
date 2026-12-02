"""The extraction eval dataset (docs/evals/links.toml): loading, validation and filtering.

Entries start as `placeholder` (never run), become `candidate` once a real link is filled in
(run only with --include-candidates) and `verified` once the hand labels are checked. No media,
captions or transcripts are ever stored here: only the link, the platform and the labels.
"""

import hashlib
import re
import tomllib
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args

from mise.extraction.urls import InvalidUrl, Platform, normalize_url

Status = Literal["placeholder", "candidate", "verified"]
STATUSES: tuple[str, ...] = get_args(Status)
PLATFORMS: tuple[str, ...] = get_args(Platform)
SUPPORTED_VERSION = 1
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class DatasetError(ValueError):
    """The dataset file is malformed. The message lists every problem found."""


@dataclass(frozen=True)
class EvalEntry:
    id: str
    status: Status
    platform: Platform
    url: str
    is_recipe: bool
    # One label per ingredient line; "scallion|green onion" lists synonyms for one ingredient.
    ingredients: tuple[str, ...] = ()
    notes: str = ""


@dataclass(frozen=True)
class EvalSet:
    entries: tuple[EvalEntry, ...]
    sha256: str


def _entry(raw: Any, index: int, errors: list[str]) -> EvalEntry | None:
    where = f"link #{index + 1}"
    if not isinstance(raw, dict):
        errors.append(f"{where}: not a table")
        return None
    entry_id = raw.get("id")
    if isinstance(entry_id, str):
        where = f"link '{entry_id}'"
    problems: list[str] = []
    if not isinstance(entry_id, str) or not _ID.match(entry_id):
        problems.append("id must be lowercase letters, digits, '-' or '_'")
    status = raw.get("status")
    if status not in STATUSES:
        problems.append(f"status must be one of {', '.join(STATUSES)}")
    platform = raw.get("platform")
    if platform not in PLATFORMS:
        problems.append(f"platform must be one of {', '.join(PLATFORMS)}")
    url = raw.get("url")
    if not isinstance(url, str) or not url.strip():
        problems.append("url must be a non-empty string")
    is_recipe = raw.get("is_recipe")
    if not isinstance(is_recipe, bool):
        problems.append("is_recipe must be true or false")
    ingredients = raw.get("ingredients", [])
    if not isinstance(ingredients, list) or not all(
        isinstance(i, str) and i.strip() for i in ingredients
    ):
        problems.append("ingredients must be a list of non-empty strings")
        ingredients = []
    notes = raw.get("notes", "")
    if not isinstance(notes, str):
        problems.append("notes must be a string")
        notes = ""
    if problems:
        errors.extend(f"{where}: {p}" for p in problems)
        return None

    if status != "placeholder":
        try:
            actual = normalize_url(str(url)).platform
        except InvalidUrl as exc:
            errors.append(f"{where}: url is not importable ({exc.code})")
        else:
            if actual != platform:
                errors.append(f"{where}: platform is '{platform}' but the url is on '{actual}'")
    if status == "verified" and is_recipe and not ingredients:
        errors.append(f"{where}: a verified recipe link needs at least one ingredient label")
    return EvalEntry(
        id=str(entry_id),
        status=status,  # type: ignore[arg-type]
        platform=platform,  # type: ignore[arg-type]
        url=str(url),
        is_recipe=bool(is_recipe),
        ingredients=tuple(i.strip() for i in ingredients),
        notes=notes,
    )


def parse_dataset(data: bytes) -> EvalSet:
    # Hash the LF form so a CRLF checkout (Windows) gives the same sha256 as Linux.
    data = data.replace(b"\r\n", b"\n")
    try:
        doc = tomllib.loads(data.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise DatasetError(f"not valid TOML: {exc}") from None
    errors: list[str] = []
    if doc.get("version") != SUPPORTED_VERSION:
        errors.append(f"version must be {SUPPORTED_VERSION}")
    raw_links = doc.get("link", [])
    if not isinstance(raw_links, list):
        raise DatasetError("'link' must be an array of tables ([[link]])")
    entries: list[EvalEntry] = []
    for index, raw in enumerate(raw_links):
        entry = _entry(raw, index, errors)
        if entry is not None:
            entries.append(entry)
    seen: set[str] = set()
    for entry in entries:
        if entry.id in seen:
            errors.append(f"duplicate id '{entry.id}'")
        seen.add(entry.id)
    if errors:
        raise DatasetError("\n".join(errors))
    return EvalSet(tuple(entries), hashlib.sha256(data).hexdigest())


def load_dataset(path: Path) -> EvalSet:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise DatasetError(f"cannot read {path}: {exc.strerror}") from None
    return parse_dataset(data)


def runnable(
    ds: EvalSet, *, include_candidates: bool = False, only: Collection[str] | None = None
) -> list[EvalEntry]:
    """Entries a run will fetch: verified, plus candidates on request. Never placeholders."""
    allowed = {"verified", "candidate"} if include_candidates else {"verified"}
    return [e for e in ds.entries if e.status in allowed and (only is None or e.id in only)]
