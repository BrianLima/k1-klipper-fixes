#!/usr/bin/env python3
"""Apply the Creality K1 config fixes. Run this on the printer."""
import argparse
import difflib
import json
import os
import platform
import re
import shutil
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
API = "http://127.0.0.1:7125"
CONFIG = "/usr/data/printer_data/config"
IDLE = ("standby", "complete", "cancelled")
SAVE_CONFIG = re.compile(r"^#\*# <-+ SAVE_CONFIG", re.M)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def split_sections(text):
    """Split into [header, text] pairs; the first header is empty."""
    sections = [["", ""]]
    for line in text.splitlines(True):
        match = re.match(r"\[([^\]]+)\]", line)
        if match:
            sections.append([match.group(1).strip(), ""])
        sections[-1][1] += line
    return sections


def has_section(text, name):
    return any(header == name for header, _ in split_sections(text))


def comment_out(body):
    return "".join(
        "#" + line if line.strip() and not line.startswith("#") else line
        for line in body.splitlines(True))


def disable_soc_fan(text):
    return "".join(
        comment_out(body) if header == "temperature_fan soc_fan" else body
        for header, body in split_sections(text))


def fix_chamber_fan(text, replacement):
    if not has_section(text, "temperature_fan chamber_fan"):
        return text
    out = []
    for header, body in split_sections(text):
        if header == "temperature_fan chamber_fan":
            body = comment_out(body)
        elif header == "gcode_macro M141":
            body = replacement
        elif header == "gcode_macro M191":
            body = body.replace('SENSOR="temperature_fan chamber_fan"',
                                'SENSOR="temperature_sensor chamber_temp"')
        out.append(body)
    return "".join(out)


def add_missing_macros(text, macros, existing):
    block = "".join(body for header, body in split_sections(macros)
                    if header and header not in existing)
    if not block:
        return text
    marker = SAVE_CONFIG.search(text)
    if marker:
        return text[:marker.start()] + block + text[marker.start():]
    return text.rstrip("\n") + "\n\n" + block


def config_sections(config):
    """Return every active section, ignoring backups and hidden files."""
    found = set()
    for root, _, names in os.walk(config):
        for name in names:
            if (name.endswith(".cfg") and not name.startswith(".")
                    and not re.match(r"printer-\d{8}_", name)):
                found.update(header for header, _ in
                             split_sections(read(os.path.join(root, name))))
    return found


def plan(config):
    """Return {path: (old text, new text)} for the files that need changes."""
    printer = os.path.join(config, "printer.cfg")
    fans = os.path.join(config, "Helper-Script", "fans-control.cfg")
    sections = config_sections(config)
    changes = {}
    if os.path.exists(fans):
        old = read(fans)
        new = disable_soc_fan(old)
        if {"output_pin fan1", "temperature_sensor chamber_temp"} <= sections:
            new = fix_chamber_fan(
                new, read(os.path.join(HERE, "macros", "chamber_fan.cfg")))
        else:
            print("Skipping the chamber fan fix: [output_pin fan1] or "
                  "[temperature_sensor chamber_temp] is missing")
        if new != old:
            changes[fans] = (old, new)
    old = read(printer)
    new = add_missing_macros(
        old, read(os.path.join(HERE, "macros", "unsupported_commands.cfg")),
        sections)
    if new != old:
        changes[printer] = (old, new)
    return changes


def call(path, method="GET"):
    request = urllib.request.Request(API + path, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())["result"]


def check_model(force):
    """The K1 family and K2 SE are MIPS; the K2, K2 Pro and K2 Plus are ARM."""
    machine = platform.machine()
    if not machine.startswith("mips") and not force:
        sys.exit("Stopped: this isn't a K1-family printer (processor: %s). The "
                 "K2, K2 Pro and K2 Plus are not supported. Use --force to run "
                 "anyway" % machine)


def check_ready():
    status = call("/printer/objects/query?print_stats"
                  "&configfile=save_config_pending")["status"]
    if status["print_stats"]["state"] not in IDLE:
        sys.exit("Stopped: the printer is not idle")
    if status["configfile"]["save_config_pending"]:
        sys.exit("Stopped: there are unsaved config changes that a restart "
                 "would discard. Run SAVE_CONFIG or FIRMWARE_RESTART first")


def restart():
    call("/printer/firmware_restart", "POST")
    info = {"state": "unknown", "state_message": ""}
    for _ in range(25):
        time.sleep(3)
        try:
            info = call("/printer/info")
        except OSError:
            continue
        if info["state"] in ("ready", "error", "shutdown"):
            break
    print("Klipper: %s. %s" % (info["state"], info["state_message"]))
    return info["state"] == "ready"


def replace_file(path, text):
    """Write a regular file, replacing a symlink instead of its target."""
    with open(path + ".new", "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path + ".new", 0o644)
    os.replace(path + ".new", path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="show the changes without applying them")
    parser.add_argument("--config", default=CONFIG,
                        help="config folder (default: %(default)s)")
    parser.add_argument("--force", action="store_true",
                        help="run on unsupported printers, such as the K2")
    args = parser.parse_args()
    check_model(args.force)
    changes = plan(args.config)
    if not changes:
        print("Nothing to do: all fixes are already in place")
        return
    for path, (old, new) in changes.items():
        print("".join(difflib.unified_diff(
            old.splitlines(True), new.splitlines(True), path, path + " (new)")))
    if args.dry_run:
        print("Dry run: nothing was changed")
        return

    check_ready()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for path in changes:
        shutil.copyfile(path, "%s.bak-%s" % (path, stamp))
        print("Backup: %s.bak-%s" % (path, stamp))
    for path, (_, new) in changes.items():
        replace_file(path, new)
    if not restart():
        for path, (old, _) in changes.items():
            replace_file(path, old)
        print("Klipper did not start, so the old config was restored")
        restart()
        sys.exit(1)
    print("Done")


if __name__ == "__main__":
    main()
