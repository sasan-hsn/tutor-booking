AVATAR_COLORS = [
    "#4F7A62",
    "#5A7D9A",
    "#8D6B99",
    "#B36A50",
    "#4E827D",
    "#7F7159",
    "#676C9E",
    "#6C8558",
]


def get_avatar_color(user_id):
    safe_id = user_id or 0
    return AVATAR_COLORS[safe_id % len(AVATAR_COLORS)]
