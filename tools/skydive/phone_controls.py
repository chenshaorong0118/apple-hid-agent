"""Share one keyboard contract with the model and the local dispatcher."""

SHORTCUTS = {"h": "home", "s": "spotlight", "b": "back", "e": "enter", "d": "backspace"}
ZOOM = {"i": (100, 270), "o": (270, 100)}  # horizontal radii in thousandths of screen width
ROTATE = {"r": 45, "l": -45}  # screen degrees, positive clockwise
KEYS = {**SHORTCUTS, **{v: v for v in SHORTCUTS.values()}}


def phone_context():
    bindings = ", ".join(f"{k}={v}" for k, v in SHORTCUTS.items())
    return (
        f"Full iPhone screen. Dedicated computer.press keys: {bindings}. "
        "Use press h for immediate Bluetooth Home even during video playback. "
        "Focus the field once. Use computer.text for English, Chinese and all other languages, even single letters. "
        "Unicode works with any keyboard layout. Never switch keyboards or tap onscreen keys to type. "
        "Send mixed languages together in one computer.text per line. For requested line breaks press e separately. "
        "If text is missing, check focus on a fresh frame and retry only the missing text. "
        "To launch an app, look on Home or press s and search by name in Spotlight. "
        "System Settings is the iOS gear app 设置, with Wi-Fi and Bluetooth. "
        "Absolute moves use video pixels. Move then left click to tap. "
        "Drag, move, release for a swipe. Positive vertical scroll goes down. "
        "For maps or photos use computer.press key i for two-finger zoom in (spread, 放大), "
        "key o for two-finger zoom out (pinch, 缩小). These are gestures, not text. "
        "For two-finger rotation use computer.press key r clockwise (顺时针旋转), "
        "key l counterclockwise (逆时针旋转), about 45 degrees per gesture. "
        "Move to a visible target immediately before the key to center there, or press alone for screen center. "
        "Use one gesture at a time and check the result before repeating. "
        "After navigation wait for a fresh screen and verify the destination. "
        "An input receipt or moving video alone does not confirm navigation."
    )
