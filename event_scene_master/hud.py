"""プレビューに示す HUD（メッセージウィンドウと選択肢）の位置、大きさ、文字、色。

命令は、スタイルの番号だけを持つ。ゲームで実際に表示する形は、ゲームの側で番号ごとに決める。
位置は、仮想画面の左上を (0, 0) とし、右と下を正とするピクセル数。
"""

STYLES, GRID, MINIMUM_SIZE, MAXIMUM_FONT = 4, 8, 8, 512
KINDS = ("message", "choices")
KEYS = ("x", "y", "width", "height", "fontSize", "color", "textColor")


def new_hud():
    """編集していない HUD。None のスタイルは、解像度から決まる既定の形になる。"""
    return {kind: [None] * STYLES for kind in KINDS}


def snap(value):
    return round(value / GRID) * GRID


def default_styles(resolution):
    """解像度から決まる、既定のスタイル。{種類: [スタイル]}"""
    width, height = resolution["width"], resolution["height"]
    margin = max(GRID, snap(width / 32))

    def style(color, left, top, right, bottom):
        x, y = snap(left), snap(top)
        return {"x": x, "y": y, "width": max(MINIMUM_SIZE, snap(right) - x), "height": max(MINIMUM_SIZE, snap(bottom) - y),
                "fontSize": max(10, height // 15), "color": color, "textColor": "#FFFFFFFF"}

    message, choices = "#EC121826", "#F624324C"
    return {
        # 下、上、中央、下で幅が狭いもの
        "message": [style(message, margin, height * .66, width - margin, height - margin),
                    style(message, margin, margin, width - margin, margin + height * .28),
                    style(message, margin, height * .36, width - margin, height * .64),
                    style(message, width * .2, height * .66, width * .8, height - margin)],
        # 上（問いかけの文に重ならない）、中央、左、右
        "choices": [style(choices, width * .15, margin, width * .85, height * .64),
                    style(choices, width * .15, height * .3, width * .85, height * .9),
                    style(choices, margin, margin, width * .45, height * .64),
                    style(choices, width * .55, margin, width - margin, height * .64)]}


def styles(shared):
    """既定で補った、すべてのスタイル。{種類: [スタイル]}"""
    return {kind: [edited or found for edited, found in zip(shared["hud"][kind], defaults)]
            for kind, defaults in default_styles(shared["resolution"]).items()}


def replaced(hud, kind, index, style):
    """1 つのスタイルだけを変えた、新しい HUD。"""
    return {**hud, kind: [style if place == index else item for place, item in enumerate(hud[kind])]}
