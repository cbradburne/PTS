#!/usr/bin/env python3
"""
The list at the top of tools/build.sh names every target and every option.

That list is where a person looks to find out what can be built and what can
be switched, and it is a comment, which nothing else checks.  Add a target or
an option further down, forget the list, and the list goes on looking
complete.  This test reads both halves of the file and holds them together:

  1. TARGETS lists every target sketch_for() knows, and no other
  2. its * marks are exactly the targets a plain tools/build.sh compiles
  3. OPTIONS lists every ${NAME:-} the script reads, and no other

Run directly, or via tools/run_tests.sh with the rest.  An argument names
another copy of build.sh to check instead.
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
path = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "tools/build.sh"
lines = path.read_text(encoding="utf-8").splitlines()

# The header is the comment block after the #! line, up to the first line that
# is not a comment.  Everything after it is the script.
end = 1
while end < len(lines) and lines[end].startswith("#"):
    end += 1
header = lines[1:end]
body = "\n".join(lines[end:])


def section(title):
    """The header's lines from '# TITLE' to the next empty comment line."""
    start = next((i for i, l in enumerate(header) if re.match(rf"# {title}\b", l)), None)
    assert start is not None, f"build.sh's header has no {title} section"
    out = []
    for l in header[start + 1:]:
        if l.strip() == "#":
            break
        out.append(l)
    return out


# A target's line is "#   name  [*]  what it is"; the lines that carry its
# description on are indented further, so they never start a name.
listed = {}
for l in section("TARGETS"):
    m = re.match(r"#   ([a-z0-9]+) +(\*)? +\S", l)
    if m:
        listed[m.group(1)] = bool(m.group(2))

known = set(re.findall(r'^\s*([a-z0-9]+)\)\s+echo "\$REPO/firmware/', body, re.M))
m = re.search(r'^targets="\$\{\*:-([^}"]*)\}"', body, re.M)
assert m, "build.sh's default target list (targets=\"${*:-...}\") was not found"
default = set(m.group(1).split())

print("1. every target is listed:")
missing = sorted(known - set(listed))
assert not missing, f"build.sh builds these, but they are not in the TARGETS list: {missing}"
extra = sorted(set(listed) - known)
assert not extra, f"the TARGETS list names these, but build.sh has no such target: {extra}"
print(f"   {len(known)} targets, the same in the list and in sketch_for()   OK")

print("\n2. the * marks are the default set:")
unmarked = sorted(default - {t for t, star in listed.items() if star})
assert not unmarked, f"a plain tools/build.sh compiles these, but the list does not mark them *: {unmarked}"
overmarked = sorted({t for t, star in listed.items() if star} - default)
assert not overmarked, f"the list marks these *, but a plain tools/build.sh does not compile them: {overmarked}"
print(f"   {' '.join(sorted(default))}   OK")

# An option is something the script reads from the environment.  Under set -u
# an unset variable stops the script, so every one is read as ${NAME:-} at
# least once; the script's own variables never are.
opts = set()
for l in section("OPTIONS"):
    m = re.match(r"#     ([A-Z][A-Z0-9_]*)=", l)
    if m:
        opts.add(m.group(1))
read = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*):-", body))

print("\n3. every option is listed:")
missing = sorted(read - opts)
assert not missing, f"build.sh reads these, but they are not in the OPTIONS list: {missing}"
extra = sorted(opts - read)
assert not extra, f"the OPTIONS list names these, but build.sh never reads them: {extra}"
print(f"   {len(read)} options, the same in the list and in the script   OK")

print("\nALL CHECKS PASSED")
