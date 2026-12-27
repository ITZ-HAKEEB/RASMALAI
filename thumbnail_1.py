# Copyright (c) 2025 AnonymousX1025
# Licensed under the MIT License.
# This file is part of AnonXMusic

import io
import os
import random
import re
import time
import unicodedata
import uuid
import aiohttp
from PIL import (
    Image,
    ImageDraw,
    ImageEnhance,
    ImageFilter,
    ImageFont,
    ImageOps,
)

from anony import config, logger
from anony.helpers import Track

# Vibrant palette of border & accent colors randomly chosen per playback
BORDER_PALETTES = [
    {"name": "Crimson Red", "border": (245, 45, 65, 255), "glow": (245, 45, 65, 110), "accent": (245, 55, 75, 255)},
    {"name": "Neon Green", "border": (46, 213, 115, 255), "glow": (46, 213, 115, 110), "accent": (46, 213, 115, 255)},
    {"name": "Electric Cyan", "border": (0, 205, 255, 255), "glow": (0, 205, 255, 110), "accent": (0, 205, 255, 255)},
    {"name": "Radiant Amber", "border": (255, 195, 45, 255), "glow": (255, 195, 45, 110), "accent": (255, 195, 45, 255)},
    {"name": "Hot Magenta", "border": (255, 65, 165, 255), "glow": (255, 65, 165, 110), "accent": (255, 65, 165, 255)},
    {"name": "Royal Purple", "border": (165, 95, 245, 255), "glow": (165, 95, 245, 110), "accent": (165, 95, 245, 255)},
    {"name": "Sunset Coral", "border": (255, 110, 60, 255), "glow": (255, 110, 60, 110), "accent": (255, 110, 60, 255)},
    {"name": "Onyx Black", "border": (25, 28, 35, 255), "glow": (0, 0, 0, 160), "accent": (240, 185, 60, 255)},
    {"name": "Pure White", "border": (250, 250, 255, 245), "glow": (255, 255, 255, 75), "accent": (240, 185, 60, 255)},
]


def clean_display_text(text: str) -> str:
    """
    Normalizes fancy Unicode math / bold / script / gothic / fullwidth alphabets
    to clean standard characters and strips emojis that cause missing glyph boxes.
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    chars = []
    for c in text:
        o = ord(c)
        if o > 0xFFFF or (0xD800 <= o <= 0xDFFF) or (0xE000 <= o <= 0xF8FF):
            continue
        if (0x2600 <= o <= 0x27BF) or (0xFE00 <= o <= 0xFE0F):
            continue
        chars.append(c)
    cleaned = re.sub(r"\s+", " ", "".join(chars)).strip()
    return cleaned or text


def parse_song_info(title: str, channel: str | None = None) -> tuple[str, str]:
    """
    Cleans clutter from YouTube titles (e.g. [Official Video], 4K, Lyrics, Emojis)
    and intelligently separates Song Title from Artist without dropping content.
    """
    if not title:
        return "Unknown Track", "Vampire Network"

    # Normalize stylized unicode math bold / gothic characters
    t = unicodedata.normalize("NFKC", title)
    t = re.sub(r"\[.*?\]", "", t)
    t = re.sub(
        r"\(.*?(?:official|video|audio|lyrics|hd|4k|remix|version|visualizer|slowed|reverb).*?\)",
        "",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"\|\s*.*$", "", t).strip()

    parsed_title = t
    parsed_artist = channel or "Vampire Network"

    if " - " in t:
        parts = t.split(" - ", 1)
        p1 = parts[0].strip(" \"'|-")
        p2 = parts[1].strip(" \"'|-")
        if len(p1) >= 2 and len(p2) >= 2:
            parsed_title, parsed_artist = p1, p2
        elif len(p1) >= 2:
            parsed_title = p1
        elif len(p2) >= 2:
            parsed_title = p2

    parsed_title = parsed_title.strip(" \"'|-")
    if not parsed_title or len(parsed_title.strip(" \"'|-")) < 2:
        parsed_title = t or title

    clean_t = clean_display_text(parsed_title)
    clean_a = clean_display_text(parsed_artist)

    if not clean_t or len(clean_t.strip(" -•|_~")) == 0:
        clean_t = clean_display_text(title) or "Vampire Track"
    if not clean_a or len(clean_a.strip(" -•|_~")) == 0:
        clean_a = "Vampire Network"

    return clean_t, clean_a


_LOOKALIKE_TRANS = str.maketrans({
    "ι": "i", "ɪ": "i", "ı": "i",
    "δ": "s", "ꜱ": "s",
    "ᴧ": "a", "ᴀ": "a", "𝖺": "a",
    "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᑯ": "d",
    "ᴇ": "e", "ғ": "f", "ɢ": "g", "ʜ": "h", "ꫝ": "h",
    "ᴊ": "j", "ᴋ": "k", "ʟ": "l", "ᴍ": "m", "ɴ": "n",
    "ᴏ": "o", "ᴘ": "p", "ǫ": "q", "ʀ": "r", "ᴛ": "t",
    "ᴜ": "u", "ᴠ": "v", "ᴡ": "w", "ʏ": "y", "ᴢ": "z",
})


def _clean_requester_name(raw_user: str | None) -> str:
    text = re.sub(r"<[^>]+>", "", str(raw_user or "")).strip()
    norm = unicodedata.normalize("NFKC", text).translate(_LOOKALIKE_TRANS)
    chars = []
    for uchar in norm:
        o = ord(uchar)
        if o > 0xFFFF or (0x2600 <= o <= 0x27BF) or (0xFE00 <= o <= 0xFE0F):
            continue
        if uchar.isspace():
            chars.append(" ")
        elif uchar.isascii() or (0x0900 <= o <= 0x097F):
            chars.append(uchar)
    cleaned = re.sub(r"\s+", " ", "".join(chars)).strip()
    return cleaned or "Listener"


def _dominant_accent(img: Image.Image) -> tuple[int, int, int]:
    tiny = img.convert("RGB").resize((12, 12), Image.Resampling.BILINEAR)
    pixels = list(tiny.get_flattened_data() if hasattr(tiny, "get_flattened_data") else tiny.getdata())
    r = sum(p[0] for p in pixels) // len(pixels)
    g = sum(p[1] for p in pixels) // len(pixels)
    b = sum(p[2] for p in pixels) // len(pixels)
    return (min(255, int(r * 1.15)), min(255, int(g * 0.95)), min(255, int(b * 0.95)))


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


class Thumbnail:
    def __init__(self):
        base_dir = os.path.dirname(__file__)
        cinzel_path = os.path.join(base_dir, "Cinzel.ttf")
        poppins_bold = os.path.join(base_dir, "Poppins-Bold.ttf")
        poppins_reg = os.path.join(base_dir, "Poppins-Regular.ttf")
        raleway_bold = os.path.join(base_dir, "Raleway-Bold.ttf")
        inter_light = os.path.join(base_dir, "Inter-Light.ttf")

        def load_font(primary: str, fallback: str, size: int):
            if os.path.exists(primary):
                return ImageFont.truetype(primary, size)
            elif os.path.exists(fallback):
                return ImageFont.truetype(fallback, size)
            return ImageFont.load_default()

        # Header & UI fonts
        self.f_brand = load_font(cinzel_path, raleway_bold, 20)
        self.f_sub = load_font(cinzel_path, raleway_bold, 12)
        self.f_logo_s = load_font(poppins_bold, raleway_bold, 30)
        self.f_logo_tiny = load_font(poppins_bold, raleway_bold, 8)

        # Track info & requester fonts (Poppins gives crisp English + Devanagari support)
        self.f_title = load_font(poppins_bold, raleway_bold, 36)
        self.f_artist = load_font(poppins_reg, inter_light, 22)
        self.f_time = load_font(poppins_reg, inter_light, 18)
        self.f_badge = load_font(poppins_bold, raleway_bold, 13)
        self.f_micro = load_font(poppins_bold, raleway_bold, 12)
        self.f_req_name = load_font(poppins_bold, raleway_bold, 19)
        self.f_req_lbl = load_font(poppins_bold, raleway_bold, 11)
        self.f_avatar_init = load_font(poppins_bold, raleway_bold, 22)

        self.session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession()

    async def close(self) -> None:
        if self.session and not self.session.closed:
            await self.session.close()

    async def save_thumb(self, output_path: str, url: str) -> str:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession()
        async with self.session.get(url) as resp:
            with open(output_path, "wb") as f:
                f.write(await resp.read())
        return output_path

    def _build_initial_avatar(self, name: str, diameter: int) -> Image.Image:
        img = Image.new("RGBA", (diameter, diameter), (255, 0, 58, 255))
        draw = ImageDraw.Draw(img)
        draw.ellipse((0, 0, diameter, diameter), fill=(215, 22, 68, 255))
        letter = (name[0].upper() if name else "U")
        lw = draw.textlength(letter, font=self.f_avatar_init)
        draw.text(((diameter - lw) / 2, (diameter - 26) / 2), letter, font=self.f_avatar_init, fill=(255, 255, 255, 255))
        return img

    async def _get_requester_avatar(
        self, bot_client, user_id: int | None, requester_name: str, diameter: int = 46
    ) -> Image.Image:
        if user_id and user_id > 0:
            os.makedirs("cache/avatars", exist_ok=True)
            avatar_cache = f"cache/avatars/{user_id}.jpg"
            try:
                if os.path.exists(avatar_cache) and (time.time() - os.path.getmtime(avatar_cache)) < 3600:
                    return Image.open(avatar_cache).convert("RGBA")
            except Exception:
                pass

            client = bot_client
            if client is None:
                try:
                    from anony import app
                    client = app
                except Exception:
                    client = None

            if client is not None and getattr(client, "is_connected", False):
                try:
                    async for photo in client.get_chat_photos(user_id, limit=1):
                        buf = await client.download_media(photo.file_id, in_memory=True)
                        if buf:
                            buf.seek(0)
                            dp_img = Image.open(buf).convert("RGB")
                            dp_img.save(avatar_cache, "JPEG", quality=90)
                            return dp_img.convert("RGBA")
                        break
                except Exception:
                    pass

        return self._build_initial_avatar(requester_name, diameter)

    async def generate(
        self,
        song: Track,
        size=(1280, 720),
        bot_client=None,
        user_id: int | None = None,
    ) -> str:
        try:
            os.makedirs("cache", exist_ok=True)
            raw_user = str(getattr(song, "user", "") or "")
            if user_id is None:
                m_uid = re.search(r"tg://user\?id=(\d+)", raw_user)
                if m_uid:
                    user_id = int(m_uid.group(1))

            cache_key = f"{song.id}_{user_id}" if user_id else str(song.id)
            output = f"cache/{cache_key}.png"
            if os.path.exists(output):
                return output

            # 1. Download YouTube original thumbnail
            if self.session is None or self.session.closed:
                self.session = aiohttp.ClientSession()

            raw_img = None
            thumb_urls = []
            if getattr(song, "thumbnail", None):
                thumb_urls.append(song.thumbnail)
            if getattr(song, "id", None):
                thumb_urls.extend([
                    f"https://i.ytimg.com/vi/{song.id}/maxresdefault.jpg",
                    f"https://i.ytimg.com/vi/{song.id}/hqdefault.jpg",
                    f"https://i.ytimg.com/vi/{song.id}/mqdefault.jpg",
                    f"https://i.ytimg.com/vi/{song.id}/default.jpg",
                ])

            for turl in thumb_urls:
                if not turl:
                    continue
                try:
                    async with self.session.get(
                        turl, timeout=aiohttp.ClientTimeout(total=5)
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.read()
                            if len(data) > 500:
                                raw_img = Image.open(io.BytesIO(data)).convert("RGBA")
                                break
                except Exception:
                    continue

            if not raw_img:
                return config.DEFAULT_THUMB

            W, H = size
            dom = _dominant_accent(raw_img)
            requester_name = _clean_requester_name(raw_user)

            def _ellipsize(draw_obj: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
                if draw_obj.textlength(text, font=font) <= max_w:
                    return text
                while len(text) > 1 and draw_obj.textlength(text + "...", font=font) > max_w:
                    text = text[:-1]
                return text.rstrip() + "..."

            def _wrap_two_lines(draw_obj: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
                words = text.split()
                if not words:
                    return [text]
                lines = []
                cur = words[0]
                for w in words[1:]:
                    test = f"{cur} {w}"
                    if draw_obj.textlength(test, font=font) <= max_w:
                        cur = test
                    else:
                        lines.append(cur)
                        cur = w
                        if len(lines) == 1:
                            break
                if len(lines) == 1:
                    idx = len(" ".join(lines).split()) + 1
                    tail = " ".join(words[idx - 1:])
                    lines.append(_ellipsize(draw_obj, tail, font, max_w))
                else:
                    lines.append(_ellipsize(draw_obj, cur, font, max_w))
                return lines[:2]

            def _add_shadow(canvas: Image.Image, box: tuple[int, int, int, int], radius: int, blur: int = 24, alpha: int = 210) -> Image.Image:
                layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
                ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=(0, 0, 0, alpha))
                layer = layer.filter(ImageFilter.GaussianBlur(blur))
                return Image.alpha_composite(canvas, layer)

            # 2. Atmospheric Blurred Backdrop + Dual Vibrant Radial Aura
            bg = ImageOps.fit(raw_img, size, method=Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(55))
            bg = ImageEnhance.Brightness(bg).enhance(0.22).convert("RGBA")

            veil = Image.new("RGBA", size, (10, 10, 16, 155))
            bg = Image.alpha_composite(bg, veil)

            aura = Image.new("RGBA", size, (0, 0, 0, 0))
            ad = ImageDraw.Draw(aura)
            ad.ellipse((-120, 60, 680, 740), fill=(*dom, 72))
            ad.ellipse((640, -140, 1420, 560), fill=(255, 0, 64, 64))
            ad.ellipse((780, 340, 1340, 820), fill=(255, 95, 55, 45))
            aura = aura.filter(ImageFilter.GaussianBlur(95))
            bg = Image.alpha_composite(bg, aura)

            # 3. Outer Frosted Glass Container (radius=34 + matching specular corner arc)
            cx, cy, cw, ch = 52, 46, W - 104, H - 92
            bg = _add_shadow(bg, (cx + 4, cy + 18, cx + cw + 4, cy + ch + 18), radius=34, blur=34, alpha=220)
            card = Image.new("RGBA", size, (0, 0, 0, 0))
            cd = ImageDraw.Draw(card)
            cd.rounded_rectangle(
                (cx, cy, cx + cw, cy + ch),
                radius=34,
                fill=(16, 17, 24, 210),
                outline=(255, 255, 255, 48),
                width=2,
            )
            cd.arc((cx, cy, cx + 68, cy + 68), start=180, end=270, fill=(255, 255, 255, 130), width=2)
            bg = Image.alpha_composite(bg, card)

            # 4. Header Bar
            d = ImageDraw.Draw(bg)
            d.rounded_rectangle((cx + 38, cy + 26, cx + 44, cy + 70), radius=3, fill=(255, 0, 58, 255))
            d.text((cx + 58, cy + 24), "VAMPIRE NETWORK", font=self.f_brand, fill=(255, 255, 255, 240))
            d.text((cx + 58, cy + 52), "YOUTUBE MUSIC  •  ULTRA STUDIO", font=self.f_micro, fill=(255, 115, 138, 230))

            pill_r_layer = Image.new("RGBA", size, (0, 0, 0, 0))
            prd = ImageDraw.Draw(pill_r_layer)
            bx_l, by_l = cx + cw - 146, cy + 28
            prd.rounded_rectangle((bx_l, by_l, bx_l + 108, by_l + 38), radius=19, fill=(255, 0, 55, 235))
            prd.polygon([(bx_l + 20, by_l + 11), (bx_l + 20, by_l + 27), (bx_l + 34, by_l + 19)], fill=(255, 255, 255, 255))
            prd.text((bx_l + 44, by_l + 10), "MUSIC", font=self.f_badge, fill=(255, 255, 255, 255))
            bg = Image.alpha_composite(bg, pill_r_layer)

            d = ImageDraw.Draw(bg)
            d.line([(cx + 38, cy + 82), (cx + cw - 38, cy + 82)], fill=(255, 255, 255, 24), width=1)

            # 5. Left 16:9 Artwork + Peeking Glossy Vinyl Disc
            vw, vh = 524, 295
            vx, vy = cx + 38, cy + 104

            disc_r = 118
            vcx, vcy = vx + vw - 14, vy + vh // 2
            v_layer = Image.new("RGBA", size, (0, 0, 0, 0))
            vd = ImageDraw.Draw(v_layer)
            vd.ellipse((vcx - disc_r, vcy - disc_r, vcx + disc_r, vcy + disc_r), fill=(22, 24, 32, 255), outline=(255, 255, 255, 95), width=2)
            for rr in range(46, disc_r - 8, 12):
                vd.ellipse((vcx - rr, vcy - rr, vcx + rr, vcy + rr), outline=(255, 255, 255, 40), width=1)
            vd.ellipse((vcx - 38, vcy - 38, vcx + 38, vcy + 38), fill=(255, 0, 58, 240))
            vd.ellipse((vcx - 10, vcy - 10, vcx + 10, vcy + 10), fill=(18, 19, 25, 255))
            bg = Image.alpha_composite(bg, v_layer)

            art_glow = Image.new("RGBA", size, (0, 0, 0, 0))
            ImageDraw.Draw(art_glow).rounded_rectangle(
                (vx - 8, vy - 8, vx + vw + 8, vy + vh + 8), radius=24, fill=(255, 18, 72, 72)
            )
            art_glow = art_glow.filter(ImageFilter.GaussianBlur(22))
            bg = Image.alpha_composite(bg, art_glow)
            bg = _add_shadow(bg, (vx + 4, vy + 14, vx + vw + 4, vy + vh + 14), radius=22, blur=24, alpha=215)

            thumb_crop = ImageOps.fit(raw_img, (vw, vh), method=Image.Resampling.LANCZOS).convert("RGBA")
            thumb_crop = ImageEnhance.Contrast(thumb_crop).enhance(1.06)
            mask = Image.new("L", (vw, vh), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, vw, vh), radius=22, fill=255)
            thumb_crop.putalpha(mask)
            bg.paste(thumb_crop, (vx, vy), thumb_crop)

            d = ImageDraw.Draw(bg)
            d.rounded_rectangle((vx, vy, vx + vw, vy + vh), radius=22, outline=(255, 255, 255, 78), width=2)

            total_time = song.duration or "03:45"
            if total_time in ("0:00", "00:00", "0", ""):
                total_time = "03:45"
            cur_time = "00:15"

            badge_layer = Image.new("RGBA", size, (0, 0, 0, 0))
            bd = ImageDraw.Draw(badge_layer)
            bd.rounded_rectangle((vx + 14, vy + vh - 40, vx + 92, vy + vh - 14), radius=9, fill=(10, 10, 16, 205), outline=(255, 255, 255, 45), width=1)
            bd.ellipse((vx + 22, vy + vh - 31, vx + 30, vy + vh - 23), fill=(255, 0, 58, 255))
            bd.text((vx + 36, vy + vh - 35), "LIVE", font=self.f_micro, fill=(255, 255, 255, 250))

            dur_tw = bd.textlength(total_time, font=self.f_micro)
            dur_w = max(58, int(dur_tw + 24))
            bd.rounded_rectangle((vx + vw - dur_w - 14, vy + vh - 40, vx + vw - 14, vy + vh - 14), radius=9, fill=(10, 10, 16, 210), outline=(255, 255, 255, 45), width=1)
            bd.text((vx + vw - dur_w - 14 + (dur_w - dur_tw) / 2, vy + vh - 35), total_time, font=self.f_micro, fill=(255, 255, 255, 250))
            bg = Image.alpha_composite(bg, badge_layer)

            # 6. Requester Card below 16:9 Artwork (User's Played Image + Name)
            ry = vy + vh + 18
            rh = 66
            req_card = Image.new("RGBA", size, (0, 0, 0, 0))
            rd = ImageDraw.Draw(req_card)
            rd.rounded_rectangle(
                (vx, ry, vx + vw, ry + rh),
                radius=18,
                fill=(255, 255, 255, 16),
                outline=(255, 255, 255, 36),
                width=1,
            )
            bg = Image.alpha_composite(bg, req_card)

            av_d = 46
            ax, ay = vx + 14, ry + (rh - av_d) // 2
            av_glow = Image.new("RGBA", size, (0, 0, 0, 0))
            ImageDraw.Draw(av_glow).ellipse((ax - 4, ay - 4, ax + av_d + 4, ay + av_d + 4), fill=(255, 0, 58, 130))
            av_glow = av_glow.filter(ImageFilter.GaussianBlur(6))
            bg = Image.alpha_composite(bg, av_glow)

            raw_dp = await self._get_requester_avatar(bot_client, user_id, requester_name, diameter=av_d)
            dp_fit = ImageOps.fit(raw_dp, (av_d, av_d), method=Image.Resampling.LANCZOS).convert("RGBA")
            dp_mask = Image.new("L", (av_d, av_d), 0)
            ImageDraw.Draw(dp_mask).ellipse((0, 0, av_d, av_d), fill=255)
            dp_fit.putalpha(dp_mask)
            bg.paste(dp_fit, (ax, ay), dp_fit)

            d = ImageDraw.Draw(bg)
            d.ellipse((ax - 2, ay - 2, ax + av_d + 2, ay + av_d + 2), outline=(255, 50, 88, 240), width=2)

            ux = ax + av_d + 16
            d.text((ux, ry + 11), "PLAYED BY", font=self.f_req_lbl, fill=(255, 135, 155, 240))
            d.text((ux, ry + 28), _ellipsize(d, requester_name, self.f_req_name, vw - 220), font=self.f_req_name, fill=(255, 255, 255, 250))

            rp_layer = Image.new("RGBA", size, (0, 0, 0, 0))
            rpd = ImageDraw.Draw(rp_layer)
            pill_x1, pill_x2 = vx + vw - 114, vx + vw - 14
            rpd.rounded_rectangle((pill_x1, ry + 18, pill_x2, ry + 48), radius=15, fill=(255, 0, 51, 38), outline=(255, 0, 51, 115), width=1)
            dj_txt = "DJ IN VC"
            dj_w = rpd.textlength(dj_txt, font=self.f_micro)
            rpd.text((pill_x1 + ((pill_x2 - pill_x1) - dj_w) / 2, ry + 25), dj_txt, font=self.f_micro, fill=(255, 175, 188, 250))
            bg = Image.alpha_composite(bg, rp_layer)

            # 7. Right Column: Pills, Title, Artist, Symmetrical Gradient Waveform, Gradient Scrubber
            rx = vx + vw + 72
            max_w = (cx + cw - 38) - rx

            pill_layer = Image.new("RGBA", size, (0, 0, 0, 0))
            pd = ImageDraw.Draw(pill_layer)
            pd.rounded_rectangle((rx, vy + 2, rx + 168, vy + 32), radius=15, fill=(255, 0, 58, 48), outline=(255, 40, 85, 145), width=1)
            pd.ellipse((rx + 11, vy + 12, rx + 19, vy + 20), fill=(255, 45, 90, 255))
            pd.text((rx + 27, vy + 8), "NOW STREAMING", font=self.f_micro, fill=(255, 185, 198, 255))

            pd.rounded_rectangle((rx + 178, vy + 2, rx + 274, vy + 32), radius=15, fill=(255, 255, 255, 22), outline=(255, 255, 255, 55), width=1)
            pd.text((rx + 195, vy + 8), "NO ADS", font=self.f_micro, fill=(235, 238, 246, 235))
            bg = Image.alpha_composite(bg, pill_layer)

            song_title, artist_name = parse_song_info(
                song.title or "Unknown Track",
                getattr(song, "channel_name", None) or getattr(song, "artist", None),
            )

            d = ImageDraw.Draw(bg)
            lines = _wrap_two_lines(d, song_title, self.f_title, max_w)
            ty = vy + 48
            for i, line in enumerate(lines):
                d.text((rx, ty + i * 44), line, font=self.f_title, fill=(255, 255, 255, 255))

            ay_txt = ty + len(lines) * 44 + 8
            d.text((rx, ay_txt), _ellipsize(d, artist_name, self.f_artist, max_w), font=self.f_artist, fill=(195, 202, 218, 240))

            # Symmetrical Mirrored Audio Waveform (Crimson -> Coral Gradient)
            wf_cy = vy + 228
            bars = [12, 22, 34, 18, 42, 28, 16, 46, 36, 20, 40, 30, 16, 34, 24, 14, 28, 18, 12, 20, 14]
            played_idx = 10
            c_start = (255, 0, 60)
            c_end = (255, 130, 75)
            for i, bh in enumerate(bars):
                bx_eq = rx + i * 17
                if bx_eq + 8 > rx + max_w:
                    break
                if i <= played_idx:
                    col = (*_lerp_color(c_start, c_end, i / max(1, played_idx)), 245)
                else:
                    col = (255, 255, 255, 58)
                d.rounded_rectangle((bx_eq, wf_cy - bh // 2, bx_eq + 8, wf_cy + bh // 2), radius=4, fill=col)

            # Gradient Scrubber Bar aligned cleanly with Requester Card
            try:
                parts = [int(p) for p in total_time.split(":")]
                total_sec = parts[-2] * 60 + parts[-1] if len(parts) >= 2 else 225
                progress_pct = max(0.14, min(0.55, 15.0 / max(1, total_sec) + 0.14))
            except Exception:
                progress_pct = 0.28

            bar_y = ry + 14
            bar_w = max_w
            fw = max(14, int(bar_w * progress_pct))

            bar_glow = Image.new("RGBA", size, (0, 0, 0, 0))
            ImageDraw.Draw(bar_glow).rounded_rectangle((rx, bar_y - 3, rx + fw, bar_y + 11), radius=7, fill=(255, 30, 78, 125))
            bar_glow = bar_glow.filter(ImageFilter.GaussianBlur(7))
            bg = Image.alpha_composite(bg, bar_glow)

            d = ImageDraw.Draw(bg)
            d.rounded_rectangle((rx, bar_y, rx + bar_w, bar_y + 8), radius=4, fill=(255, 255, 255, 48))

            seg = Image.new("RGBA", (fw, 8), (0, 0, 0, 0))
            sd = ImageDraw.Draw(seg)
            for px in range(fw):
                col = (*_lerp_color(c_start, c_end, px / max(1, fw - 1)), 255)
                sd.line([(px, 0), (px, 7)], fill=col)
            seg_mask = Image.new("L", (fw, 8), 0)
            ImageDraw.Draw(seg_mask).rounded_rectangle((0, 0, fw, 8), radius=4, fill=255)
            seg.putalpha(seg_mask)
            bg.paste(seg, (rx, bar_y), seg)

            d = ImageDraw.Draw(bg)
            kx, ky = rx + fw, bar_y + 4
            d.ellipse((kx - 11, ky - 11, kx + 11, ky + 11), fill=(255, 255, 255, 255))
            d.ellipse((kx - 5, ky - 5, kx + 5, ky + 5), fill=(255, 20, 70, 255))

            d.text((rx, bar_y + 18), cur_time, font=self.f_time, fill=(230, 232, 240, 235))
            d.text((rx + bar_w - d.textlength(total_time, font=self.f_time), bar_y + 18), total_time, font=self.f_time, fill=(230, 232, 240, 235))

            # 8. Bottom Studio Control Strip
            fy = cy + ch - 52
            d.line([(cx + 38, fy - 20), (cx + cw - 38, fy - 20)], fill=(255, 255, 255, 22), width=1)
            d.text((cx + 38, fy - 2), "HI-RES AUDIO  •  320 KBPS STEREO", font=self.f_micro, fill=(175, 182, 198, 210))

            mid_x = rx + max_w // 2
            p_glow = Image.new("RGBA", size, (0, 0, 0, 0))
            ImageDraw.Draw(p_glow).ellipse((mid_x - 32, fy - 24, mid_x + 32, fy + 40), fill=(255, 15, 70, 110))
            p_glow = p_glow.filter(ImageFilter.GaussianBlur(10))
            bg = Image.alpha_composite(bg, p_glow)

            d = ImageDraw.Draw(bg)
            d.ellipse((mid_x - 22, fy - 14, mid_x + 22, fy + 30), fill=(255, 255, 255, 252))
            d.rectangle((mid_x - 7, fy - 1, mid_x - 2, fy + 17), fill=(16, 17, 24, 255))
            d.rectangle((mid_x + 2, fy - 1, mid_x + 7, fy + 17), fill=(16, 17, 24, 255))

            d.polygon([(mid_x - 64, fy + 8), (mid_x - 44, fy - 2), (mid_x - 44, fy + 18)], fill=(225, 230, 240, 220))
            d.rectangle((mid_x - 68, fy - 2, mid_x - 64, fy + 18), fill=(225, 230, 240, 220))
            d.polygon([(mid_x + 64, fy + 8), (mid_x + 44, fy - 2), (mid_x + 44, fy + 18)], fill=(225, 230, 240, 220))
            d.rectangle((mid_x + 64, fy - 2, mid_x + 68, fy + 18), fill=(225, 230, 240, 220))

            hx, hy = mid_x + 112, fy + 8
            d.ellipse((hx - 9, hy - 7, hx, hy + 2), fill=(255, 50, 95, 235))
            d.ellipse((hx, hy - 7, hx + 9, hy + 2), fill=(255, 50, 95, 235))
            d.polygon([(hx - 9, hy - 1), (hx + 9, hy - 1), (hx, hy + 10)], fill=(255, 50, 95, 235))

            # 9. Atomically Save Final Thumbnail
            tmp_output = f"cache/.tmp_{cache_key}_{os.getpid()}_{uuid.uuid4().hex[:6]}.png"
            bg.convert("RGB").save(tmp_output, "PNG")
            os.replace(tmp_output, output)
            return output

        except Exception as ex:
            logger.error(f"Failed to generate thumbnail: {ex}")
            return config.DEFAULT_THUMB
