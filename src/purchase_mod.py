"""Builds and installs the small interface mod that writes the teams, your items, the damage you take
and your Street Brawl choices to console.log.

It is built from your Deadlock installation and put in its own folder. The only game file changed is gameinfo.gi,
which lists the folders the game loads.
"""
import re
import struct
import zlib
from functools import lru_cache
from pathlib import Path

from data import HERE

FOLDER = "deadlock_helper"  # in game/citadel
MARK = b"// Deadlock Helper"  # ends each line added to gameinfo.gi

NOT_INSTALLED, TURNED_OFF, OUT_OF_DATE = "Not installed", "Turned off", "Out of date"
INSTALLED = "Installed (loaded when Deadlock starts)"
OLD = "Installed, but older than the overlay"
LAYOUT = "panorama/layout/citadel_mods_purchased_panel.vxml_c"
SCRIPT = "panorama/scripts/deadlock_helper_purchases.vts_c"
TEMPLATE = "panorama/scripts/async.vts_c"  # game script whose wrapper is reused

# The mod replaces this layout. If Valve changes it, this copy would be out of date,
# so the original's checksum is compared, and the build is refused if it differs.
LAYOUT_CRC = 0xF1146740
LAYOUT_XML = """<root>
	<styles>
		<include src="s2r://panorama/styles/citadel_base_styles.vcss" />
		<include src="s2r://panorama/styles/citadel_mods_purchased_panel.vcss" />
	</styles>
	<scripts>
		<include src="s2r://panorama/scripts/deadlock_helper_purchases.vts_c" />
	</scripts>
	<snippets>
		<snippet name="ModIconColumn">
			<Panel class="ModIconColumn" />
		</snippet>
	</snippets>
	<CitadelModsPurchasedPanel>
		<Panel id="ModIconsContainer" />
		<Panel id="ScoreboardHoverTab">
			<Panel class="modCategoryIcon" />
		</Panel>
	</CitadelModsPurchasedPanel>
</root>
"""


class Vpk:
    """Reads a VPK archive (versions 1 and 2)."""

    def __init__(self, path):
        self.path, self.files = Path(path), {}
        with open(path, "rb") as f:
            magic, version, size = struct.unpack("<III", f.read(12))
            if magic != 0x55AA1234:
                raise ValueError(f"{path} is not a VPK archive.")
            f.seek(28 if version == 2 else 12)
            tree = f.read(size)
        self.data_start = (28 if version == 2 else 12) + size
        pos = 0

        def text():
            nonlocal pos
            end = tree.index(b"\0", pos)
            value, pos = tree[pos:end].decode("utf-8", "replace"), end + 1
            return value
        while ext := text():
            while folder := text():
                while name := text():
                    crc, preload, archive, offset, length, _ = struct.unpack_from("<IHHIIH", tree, pos)
                    pos += 18
                    self.files[f"{folder}/{name}.{ext}"] = (crc, tree[pos:pos + preload], archive, offset, length)
                    pos += preload

    def read(self, name):
        _, preload, archive, offset, length = self.files[name]
        if not length:
            return preload
        inside = archive == 0x7FFF
        path = self.path if inside else self.path.with_name(self.path.name.replace("_dir.", f"_{archive:03d}."))
        with open(path, "rb") as f:
            f.seek(offset + (self.data_start if inside else 0))
            return preload + f.read(length)


def replace_file(path, content):
    tmp = Path(path).with_suffix(".tmp")
    try:
        tmp.write_bytes(content)
        tmp.replace(path)  # refused by Windows while the game uses the file
    finally:
        tmp.unlink(missing_ok=True)


def write_vpk(path, files):
    tree, data = b"", b""
    for name, content in files.items():
        folder, _, base = name.rpartition("/")
        base, _, ext = base.rpartition(".")
        tree += b"".join(s.encode() + b"\0" for s in (ext, folder, base))
        tree += struct.pack("<IHHIIH", zlib.crc32(content), 0, 0x7FFF, len(data), len(content), 0xFFFF)
        tree += b"\0\0"  # end of names, end of folders
        data += content
    tree += b"\0"
    replace_file(path, struct.pack("<7I", 0x55AA1234, 2, len(tree), len(data), 0, 0, 0) + tree + data)


def blocks(resource):
    _, _, version, start, count = struct.unpack_from("<IHHII", resource)
    out = []
    for n in range(count):
        at = 8 + start + n * 12
        kind, offset, size = struct.unpack_from("<4sII", resource, at)
        out.append((kind, resource[at + 4 + offset:at + 4 + offset + size]))
    return version, out


def resource(version, parts):
    """Source 2 wrapper: header, block table, then blocks aligned to 16 bytes."""
    body, table, at = b"", b"", 16 + 12 * len(parts)
    for n, (kind, content) in enumerate(parts):
        body += b"\0" * (-(at + len(body)) % 16)
        table += struct.pack("<4sII", kind, at + len(body) - (16 + n * 12 + 4), len(content))
        body += content
    return struct.pack("<IHHII", at + len(body), 12, version, 8, len(parts)) + table + body


def layout_ok(pak):
    entry = pak.files.get(LAYOUT)
    return bool(entry) and entry[0] == LAYOUT_CRC


def mod_path(game):
    return Path(game) / FOLDER / "pak01_dir.vpk"


def script():
    return (HERE / "purchase_mod.js").read_bytes().replace(b"\r\n", b"\n")  # the same on every PC, whatever Git does


def build(game, out):
    pak = Vpk(Path(game) / "pak01_dir.vpk")
    if not layout_ok(pak) or TEMPLATE not in pak.files:
        raise ValueError("Deadlock changed its interface: the purchase detection mod must be updated.")
    version, parts = blocks(pak.read(LAYOUT))
    xml = LAYOUT_XML.encode()
    # Without a compiled block, the game reads the text: checksum, image count, then XML.
    layout = resource(version, [
        (b"RED2", dict(parts)[b"RED2"]),
        (b"DATA", struct.pack("<IH", zlib.crc32(xml), 0) + xml),
    ])
    js = script()
    version, parts = blocks(pak.read(TEMPLATE))
    compiled = resource(version, [(kind, js if kind == b"DATA" else content) for kind, content in parts])
    write_vpk(out, {LAYOUT: layout, SCRIPT: compiled})


def without_mod(info):
    return b"".join(line for line in info.splitlines(keepends=True) if MARK not in line)


def with_mod(info):
    """gameinfo.gi with our folder loaded first, so before the game's own files and other mods."""
    info = without_mod(info)
    paths = re.search(rb'^[ \t]*"?SearchPaths"?\s*\{([^{}]*)\}', info, re.M)
    first = paths and re.search(rb'^([ \t]*)"?Game"?[ \t]+"?citadel\b', paths[1], re.M)
    if not first:
        raise ValueError("The mod was not installed: gameinfo.gi has changed.")
    lines = [b"Game citadel/" + FOLDER.encode()]
    # Without these two, the game would take the first "Game" folder, now ours, as the one where it writes console.log.
    lines += [key + b" citadel" for key in (b"Mod", b"Write") if not re.search(rb'^[ \t]*"?' + key + rb'"?[ \t]', paths[1], re.M)]
    end = b"\r\n" if b"\r\n" in info else b"\n"
    at = paths.start(1) + first.start()
    return info[:at] + b"".join(first[1] + line + b" " + MARK + end for line in lines) + info[at:]


def install(game):
    path, out = Path(game) / "gameinfo.gi", mod_path(game)
    info = path.read_bytes()
    new = with_mod(info)
    out.parent.mkdir(exist_ok=True)
    build(game, out)  # before gameinfo.gi, which must never name a missing mod
    if new != info:
        replace_file(path, new)


def remove(game):
    path, out = Path(game) / "gameinfo.gi", mod_path(game)
    out.unlink(missing_ok=True)  # first: refused while the game uses it, and then nothing must change
    if out.parent.exists():
        out.parent.rmdir()
    info = path.read_bytes()
    new = without_mod(info)
    if new != info:
        replace_file(path, new)


@lru_cache(maxsize=1)
def layout_ok_in(path, modified):  # modified: reads this large file again only once the game has changed it
    return layout_ok(Vpk(path))


def status(game):
    """What the files say, or None if they cannot be read, for example while the game updates."""
    pak = Path(game) / "pak01_dir.vpk"
    try:
        if not mod_path(game).exists():
            return NOT_INSTALLED
        if not layout_ok_in(pak, pak.stat().st_mtime_ns):
            return OUT_OF_DATE
        if MARK not in (Path(game) / "gameinfo.gi").read_bytes():
            return TURNED_OFF
        mod = mod_path(game).read_bytes()  # not compressed
        return INSTALLED if script() in mod and LAYOUT_XML.encode() in mod else OLD
    except (OSError, ValueError, struct.error):
        return None


if __name__ == "__main__":  # for development: reinstalls the mod after a change to purchase_mod.js
    from live import find_log
    log = find_log()
    if not log:
        raise SystemExit("Deadlock was not found on this PC.")
    try:
        install(log.parent)
    except PermissionError:
        raise SystemExit("Not installed: close Deadlock, then run this again.")
    except (OSError, ValueError) as e:
        raise SystemExit(f"Not installed: {e}")
    print("Mod installed.")
