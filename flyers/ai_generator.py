import os
import io
import base64
import logging

from PIL import Image
from openai import OpenAI

logger = logging.getLogger("discord_bot")

_openai_client = OpenAI()

def generate_chatgpt_flyer_image(prompt: str, out_path: str) -> bool:
    try:
        model = os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-2.5-sunburst").strip() or "gpt-image-2.5-sunburst"
        logger.info("Generating WURD AI flyer with model: %s", model)
        result = _openai_client.images.generate(
            model=model,
            prompt=prompt,
            size="1024x1536",
            n=1
        )

        image_base64 = result.data[0].b64_json
        image_bytes = base64.b64decode(image_base64)

        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with Image.open(io.BytesIO(image_bytes)) as img:
            img.save(out_path, format="PNG")

        return os.path.isfile(out_path)

    except Exception as e:
        logger.warning(f"ChatGPT image generation failed: {e}")
        return False

def build_flyer_caption(data: dict) -> str:
    h = data["home"]
    a = data["away"]

    away_players = ", ".join(p["name"] for p in a.get("top_players", []))
    home_players = ", ".join(p["name"] for p in h.get("top_players", []))

    return (
        f"🏈 **WURD Week {data['week']}**\n"
        f"**{a['name']} ({a['record']}, OVR {a['ovr']})**\n"
        f"vs\n"
        f"**{h['name']} ({h['record']}, OVR {h['ovr']})**\n\n"
        f"⭐ **Players to Watch**\n"
        f"{a['name']}: {away_players}\n"
        f"{h['name']}: {home_players}"
    )

# v1.2: explicit announcement order and live round heading.
def flyer_week_heading(week):
    raw = str(week or "").strip()
    try:
        number = int(raw.lower().removeprefix("week_").removeprefix("week "))
    except ValueError:
        return raw.upper() or "WURD MATCHUP"
    rounds = {19: "WILD CARD", 20: "DIVISIONAL ROUND",
              21: "CONFERENCE CHAMPIONSHIPS", 23: "WURD BOWL",
              -3: "PRESEASON WEEK 1", -2: "PRESEASON WEEK 2",
              -1: "PRESEASON WEEK 3", -4: "PRESEASON WEEK 4"}
    return rounds.get(number, f"WEEK {number}")


def build_flyer_image_prompt(data: dict, *, left_id=None, right_id=None, week=None) -> str:
    h = data["home"]
    a = data["away"]
    if left_id is None and right_id is None:
        left, right = a, h  # Backward-compatible default for other callers.
    else:
        teams = {str(t.get("teamId")): t for t in (h, a)}
        if str(left_id) == str(right_id) or {str(left_id), str(right_id)} != set(teams):
            raise ValueError("Flyer display IDs do not match API teams")
        left, right = teams[str(left_id)], teams[str(right_id)]
    heading = flyer_week_heading(week if week is not None else data.get("week"))
    logger.info("[FLYER PROMPT] LEFT=%s RIGHT=%s ROUND=%s", left["name"], right["name"], heading)

    return f"""
Create a cinematic Madden NFL 27 game flyer.

MANDATORY LAYOUT:
- LEFT half: ONLY {left['name']} players, logo, colors and stats.
- RIGHT half: ONLY {right['name']} players, logo, colors and stats.
- Matchup banner must read {left['name']} vs {right['name']}, in that exact order.
- Do not swap the teams or use home/away conventions to reorder them.
- Place the exact heading "{heading}" prominently near the top, below the league logo.

League branding:
Include the official league logo at the top or center:
"WURD – Who’s UR Daddy"
Modern metallic badge, professional esports style.

Matchup (exact order):
LEFT: {left['name']} ({left['record']}, OVR {left['ovr']})
vs
RIGHT: {right['name']} ({right['record']}, OVR {right['ovr']})

Star players (keep each player on their team's assigned side):
{left['name']}: {", ".join(p.get('name', 'Unknown') + " (" + p.get('pos', '?') + ")" for p in left.get('top_players', []))}
{right['name']}: {", ".join(p.get('name', 'Unknown') + " (" + p.get('pos', '?') + ")" for p in right.get('top_players', []))}

Style requirements:
- Night stadium
- Dramatic lighting
- Team colors emphasized
- Realistic football players
- Madden NFL 27 broadcast look
- High contrast
- Include league logo prominently
"""
