"""Builds purchase-mod.vpk, the small interface mod that writes your items, the damage you take
and your Street Brawl choices to console.log.

It is built from your Deadlock installation, without modifying any game file.
"""
import os
import struct
import zlib
from pathlib import Path

from data import HERE, LOCAL

OUT = LOCAL / "purchase-mod.vpk"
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
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_bytes(struct.pack("<7I", 0x55AA1234, 2, len(tree), len(data), 0, 0, 0) + tree + data)
    tmp.replace(path)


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


def outdated(game):
    """True if the mod exists here but the game has changed the layout it replaces."""
    try:
        return OUT.exists() and not layout_ok(Vpk(Path(game) / "pak01_dir.vpk"))
    except (OSError, ValueError, struct.error):
        return False  # unreadable, for example while the game updates: checked again on next launch


def build(game, out=OUT):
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
    js = (HERE / "purchase_mod.js").read_bytes()
    version, parts = blocks(pak.read(TEMPLATE))
    script = resource(version, [(kind, js if kind == b"DATA" else content) for kind, content in parts])
    write_vpk(out, {LAYOUT: layout, SCRIPT: script})
    return out


def installed(game):
    """Copies of this mod in the game and in Deadlock Mod Manager, which renames them: recognised by their content."""
    manager = Path(os.environ["LOCALAPPDATA"]) / "dev.stormix.deadlock-mod-manager/mods"
    addons = Path(game) / "addons"
    found = []
    for path in (*addons.glob("*.vpk"), *addons.glob("*/*.vpk"), *manager.glob("*/files/*.vpk")):
        try:
            if SCRIPT in Vpk(path).files:
                found.append(path)
        except (OSError, ValueError, struct.error):
            pass  # another mod, or one part of a large archive
    return found


def update(game):
    """Rebuilds the mod and replaces its installed copies. False if it was never added in Deadlock Mod Manager."""
    copies = installed(game)
    if copies:
        content = build(game).read_bytes()
    for path in copies:
        if path.read_bytes() != content:
            tmp = path.with_suffix(".tmp")
            try:
                tmp.write_bytes(content)
                tmp.replace(path)  # refused by Windows while the game uses the file
            finally:
                tmp.unlink(missing_ok=True)
    return bool(copies)


if __name__ == "__main__":  # for development: updates the installed mod after a change to purchase_mod.js
    from live import find_log
    log = find_log()
    if not log:
        raise SystemExit("Deadlock was not found on this PC.")
    try:
        found = update(log.parent)
    except PermissionError:
        raise SystemExit("Not updated: close Deadlock, then run this again.")
    except (OSError, ValueError) as e:
        raise SystemExit(f"Not updated: {e}")
    if not found:
        raise SystemExit("The mod is not installed: add it once with 'Add Local Mod' in Deadlock Mod Manager.")
    print("Mod up to date in the game and in Deadlock Mod Manager.")
