"""Read data/seeds/bible_books.yml and emit a DAX DATATABLE(...) expression
for a calculated-table partition in Power BI.

The expression is printed to stdout so the PowerShell deploy script can
pipe it in as the source for 'Dim Bible Book'.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

SEED = Path(__file__).parent.parent / "data" / "seeds" / "bible_books.yml"


def dax_quote(s: str | None) -> str:
    if s is None:
        return '""'
    return '"' + s.replace('"', '""') + '"'


def main() -> int:
    with SEED.open(encoding="utf-8") as f:
        rows = yaml.safe_load(f) or []

    columns = [
        ("Book", "STRING", "book"),
        ("Abbreviation", "STRING", "abbreviation"),
        ("Testament", "STRING", "testament"),
        ("CanonicalOrder", "INTEGER", "canonical_order"),
        ("Genre", "STRING", "genre"),
        ("ChapterCount", "INTEGER", "chapter_count"),
        ("LanguageOfOrigin", "STRING", "language_of_origin"),
        ("TraditionalAuthor", "STRING", "traditional_author"),
        ("AliasOf", "STRING", "alias_of"),
    ]

    out: list[str] = ["DATATABLE ("]
    col_defs = ",\n    ".join(f'{dax_quote(n)}, {t}' for n, t, _ in columns)
    out.append("    " + col_defs + ",")
    out.append("    {")

    for i, r in enumerate(rows):
        vals: list[str] = []
        for _, t, key in columns:
            v = r.get(key)
            if t == "STRING":
                vals.append(dax_quote(str(v)) if v is not None else '""')
            else:
                vals.append(str(v) if v is not None else "BLANK()")
        tail = "," if i < len(rows) - 1 else ""
        out.append("        { " + ", ".join(vals) + " }" + tail)

    out.append("    }")
    out.append(")")
    sys.stdout.write("\n".join(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
