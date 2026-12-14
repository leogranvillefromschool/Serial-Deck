# DISCLAMER: THIS WAS MADE WITH AI 
# Serial Deck

A sleek control panel builder for serial devices. Design your own layout of buttons and indicators, connect to a COM port, and save the layout to load back later.

- **Buttons** send text to the serial port when clicked.
- **Indicators** glow when matching text arrives from the device.
- **Monitor** shows a live, timestamped TX/RX log and has a manual send box.
- **Layouts** save to and load from a `.json` file.

## Quick start

```bash
pip install -r requirements.txt
python serial_deck.py
```

Requires Python 3.8+ with tkinter (included with the standard Windows and macOS installers; on Linux install `python3-tk`).

No device handy? Choose **Loopback (test)** in the port list. Everything you send is echoed back, so you can try the whole app without hardware.

## Using it

1. Pick a port, baud rate and line ending in the top bar, then press **Connect**.
2. Switch to **Edit** to design the layout:
   - **Add button** / **Add indicator** to place items.
   - Drag to move, pull the corner handle to resize, double-click (or right-click) to edit.
   - Press `Delete` to remove the selected item.
3. Switch to **Run** to use it. Click buttons to send; indicators glow on a match.
4. **Save** (`Ctrl+S`) and **Open** (`Ctrl+O`) your layout.

### Button options
- **Send**: the text to transmit. Use `\n`, `\r`, `\t` for control characters. The line ending chosen in the top bar is appended.

### Indicator options
- **When this arrives**: the text to watch for.
- **Match**: `contains`, `exact`, or `regex`, with optional ignore-case.
- **Glow for (ms)**: how long it stays lit before fading. `0` keeps it lit until the **Turn off when** text arrives.

Incoming data is matched one line at a time. A message with no line ending is matched once the line goes quiet for about 80 ms.

## Building a Windows EXE

Run `build_exe.bat` (needs Python installed). The result is `dist\SerialDeck.exe`.

## Layout file format

Layouts are plain JSON, so they're easy to share or edit by hand:

```json
{
  "app": "Serial Deck",
  "version": 1,
  "settings": { "port": "COM3", "baud": "115200", "line_ending": "LF (\\n)" },
  "items": [
    { "kind": "button", "x": 40, "y": 40, "w": 140, "h": 60, "label": "LED on", "send": "LED ON", "color": "#3DE0C2" },
    { "kind": "indicator", "x": 40, "y": 140, "w": 180, "h": 60, "label": "LED", "match": "LED ON", "mode": "contains", "off": "LED OFF", "hold": 0, "color": "#3DE0C2" }
  ]
}
```
