# K1 Klipper fixes

Config fixes for rooted Creality K1 and K1C printers that use the
[Creality Helper Script](https://github.com/Guilouz/Creality-Helper-Script)
with its fan control macros.

| Symptom | Cause | Fix |
|---|---|---|
| "Unknown exception" when a print starts | The slicer sends `T0`, which the K1 doesn't have (`key61`, `Unknown command:T0`) | Adds an empty `T0` macro |
| `key61` errors at every start | The screen app sends four commands this Klipper doesn't have: `BOX_SET_PRE_LOADING`, `BOX_ENABLE_AUTO_REFILL`, `FILAMENT_RACK_MODIFY`, `LOAD_AI_SET_AI_CONTROL_PREFER` | Adds empty macros |
| "Mainboard fan exception" (Key 502) | `[temperature_fan soc_fan]` shares pin `PB2` with the stock hotend fan group, and turns the mainboard fan off below 45 °C while the hotend is hot | Disables `soc_fan`, so the fan runs whenever the hotend is above 40 °C, as stock |
| Chamber fan has two controllers | `[temperature_fan chamber_fan]` and the stock `[output_pin fan1]` both drive `PC0` | Keeps `fan1` and moves the thermostat into macros |

The link between `soc_fan` and Key 502 is the most likely explanation, not a
proven one. If the error persists, check the fan and its connector.

## Tested on

- K1 and K1C, firmware 1.3.5.22, Helper Script 6.3.0
- After the fix, the mainboard fan ran at 3,400-4,800 RPM with the hotend at
  150 °C and the SoC below 40 °C

## Install

You need root access. Run these from your computer, in this folder:

```sh
ssh root@<printer-ip> "mkdir -p /usr/data/k1-klipper-fixes"
scp -O -r apply_fixes.py macros root@<printer-ip>:/usr/data/k1-klipper-fixes/
ssh root@<printer-ip> "/usr/share/klippy-env/bin/python /usr/data/k1-klipper-fixes/apply_fixes.py --dry-run"
```

The last command only shows the changes. Run it again without `--dry-run` to
apply them.

The script:

- stops if the printer is busy or has unsaved config changes
- backs up each file as `<name>.bak-<date>` before changing it
- restarts Klipper, and restores the old config if it doesn't start
- can be run again safely; it skips fixes that are already in place

`fans-control.cfg` is normally a link into the Helper Script folder. The script
replaces it with a local copy, so Helper Script updates don't undo the fix.
Reinstalling the Helper Script's fan control feature might, so run the script
again afterwards.

## Chamber fan

The chamber fan turns on 2 °C above the target and off 2 °C below it. The
default target is 35 °C.

- `M141 S40` sets the target to 40 °C
- `M141 S0` turns the fan off and returns to the default target

Fluidd no longer shows a target slider for this fan.

## Undo

Copy each `.bak-<date>` file over its original, then run `FIRMWARE_RESTART`.

## Tests

```sh
python3 -m unittest discover tests
```

## License and credits

GPL-3.0, see [LICENSE](LICENSE). `macros/chamber_fan.cfg` replaces and is based
on the `M141` macro from the Creality Helper Script, also GPL-3.0.
