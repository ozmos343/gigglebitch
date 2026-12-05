"""v1 -> v2 dsl converter. internal migration tool: it ran once to
move the shipped presets and any stored user presets to the dsl
(the v2 syntax), and it stays around for anyone holding an old
preset text. it is not a documented feature and there is no v1
parser left in the codebase — the converter is regex-based and
self-contained, it does not parse the old format.

old line shape:  effect param=value param2=a..b | blend opacity
new line shape:  layer effect param value param2 a..b fade blend opacity

the mapping is mechanical: drop `=`, drop the `|`, spell `layer`
and `fade`. values are carried verbatim, so a range, a percent, a
fraction and a plain number all survive unchanged. comments and
blank lines pass through. a line that is already v2 (starts with
`layer` or `use`) is returned as-is, so converting twice is safe.
"""

import re

LINE_RE = re.compile(
    r"^(?P<effect>[a-z_]+)\s*"
    r"(?P<params>.*?)\s*"
    r"(?:\|\s*(?P<blend>[a-z_]+)\s*(?P<opacity>\S+)?)?\s*$"
)
PARAM_RE = re.compile(r"([a-z_][a-z0-9_]*)=(\S+)")


def convert_line(line):
    """one old-format line -> v2 line. comments, blanks and v2
    lines pass through untouched."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return line
    if stripped.startswith(("layer ", "use ")):
        return line
    m = LINE_RE.match(stripped)
    if not m:
        return line
    effect = m.group("effect")
    params = m.group("params") or ""
    parts = ["layer", effect]
    # params are name=value pairs; anything else in the params
    # stretch (e.g. a lone % after a value, "decay=50 %") is carried
    # over verbatim, in place, so the converted line still fails
    # the same way the original did instead of silently dropping it.
    for tok in params.split():
        pm = PARAM_RE.fullmatch(tok)
        if pm:
            parts.append(f"{pm.group(1)} {pm.group(2)}")
        else:
            parts.append(tok)
    blend = m.group("blend")
    if blend:
        parts.append(f"fade {blend}")
        if m.group("opacity"):
            parts.append(m.group("opacity"))
    return " ".join(parts)


def convert_text(text):
    """a whole old-format preset -> v2, line by line. a trailing
    newline is preserved, so converting is a no-op on text that is
    already the dsl (including its final newline)."""
    out = "\n".join(convert_line(l) for l in (text or "").splitlines())
    if (text or "").endswith("\n"):
        out += "\n"
    return out


def convert_presets_in_store():
    """migrate every stored user/server preset in the sqlite store
    to the dsl. returns (converted, failed) — failed is a list of
    (scope, owner_id, name) left untouched. shipped globals are
    seeded from the .glitch files, so they are converted there,
    not here. idempotent: converting an already converted text
    changes nothing."""
    from store import migrate_preset_text
    return migrate_preset_text(convert_text)


if __name__ == "__main__":
    """cli: convert old-format preset text to the dsl.
    usage: python -m gigglebitch.convert_v1 <file.glitch> [...] [--in-place]
    with no --in-place, converted text goes to stdout; with it, the
    files are rewritten. reads stdin when no file is given."""
    import sys

    args = sys.argv[1:]
    in_place = "--in-place" in args
    files = [a for a in args if a != "--in-place"]
    if not files:
        sys.stdout.write(convert_text(sys.stdin.read()))
        raise SystemExit(0)
    for path in files:
        text = open(path, encoding="utf-8").read()
        new = convert_text(text)
        if in_place:
            open(path, "w", encoding="utf-8").write(new)
            print(f"{path}: converted" if new != text else f"{path}: already the dsl")
        else:
            sys.stdout.write(new)
