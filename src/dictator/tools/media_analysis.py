"""Local frame sampling, text features and installed translation packages."""
import datetime as dt
import io
import re
from functools import lru_cache

from .kit import ToolFailure


def sample_video(data, count):
    try:
        import av
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise ToolFailure("Video analysis requires the Dictator dictation and UI dependencies (PyAV and Pillow).") from exc
    frames = []
    with av.open(io.BytesIO(data), options={"protocol_whitelist": "pipe"}) as container:
        stream = next(iter(container.streams.video), None)
        if stream is None:
            raise ToolFailure("This file has no video track.")
        if stream.codec_context.width * stream.codec_context.height > 36_000_000:
            raise ToolFailure("Video frame dimensions exceed the supported limit.")
        start = int(stream.start_time or 0)
        duration = float(stream.duration * stream.time_base) if stream.duration else (container.duration or 0) / av.time_base
        targets = [duration * i / count for i in range(count)] if duration else [0]
        for seconds in targets:
            pts = start + int(seconds / stream.time_base)
            container.seek(pts, stream=stream)
            for frame in container.decode(stream):
                if frame.pts is None or frame.pts < pts:
                    continue
                stamp = float((frame.pts - start) * stream.time_base)
                picture = frame.to_image()
                picture.thumbnail((1100, 750))
                frames.append((stamp, picture.convert("RGB")))
                break
        if not frames:
            raise ToolFailure("Could not decode any video frames.")
    sheet = Image.new("RGB", (640, 206 * ((len(frames) + 1) // 2)), "#171b21")
    draw = ImageDraw.Draw(sheet)
    encoded = []
    for i, (stamp, picture) in enumerate(frames):
        output = io.BytesIO()
        picture.save(output, "PNG")
        encoded.append((round(stamp, 3), output.getvalue()))
        picture.thumbnail((312, 178))
        x, y = 320 * (i % 2) + 4, 206 * (i // 2) + 4
        sheet.paste(picture, (x, y))
        draw.text((x, y + 180), str(dt.timedelta(seconds=round(stamp, 2))), fill="white")
    output = io.BytesIO()
    sheet.save(output, "JPEG", quality=82)
    return duration, encoded, output.getvalue()


def text_features(text):
    patterns = {"email": r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "url": r"https?://[^\s<>]+",
                "date": r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2}[./]\d{4})\b",
                "mention": r"(?<!\w)@[\w]{3,}"}
    entities = sorted(({"kind": kind, "text": match[0], "start": match.start(), "end": match.end()}
                       for kind, pattern in patterns.items() for match in re.finditer(pattern, text)),
                      key=lambda item: item["start"])[:200]
    lexicon = {"great": 1, "love": 1, "excellent": 1, "good": 1, "happy": 1, "bad": -1, "hate": -1,
               "awful": -1, "terrible": -1, "плохо": -1, "ужасно": -1, "ужасный": -1, "ненавижу": -1,
               "отлично": 1, "хорошо": 1, "нравится": 1, "люблю": 1, "yaxshi": 1, "yomon": -1}
    terms = re.findall(r"\w+", text.casefold())
    scores = [lexicon[t] * (-1 if i and terms[i - 1] in {"не", "not", "never"} else 1)
              for i, t in enumerate(terms) if t in lexicon]
    score = sum(scores) / len(scores) if scores else None
    return {"entities": entities, "sentiment": {"method": "lexicon", "score": score, "matched": len(scores)}}


@lru_cache(maxsize=1)
def _argos():
    try:
        from argostranslate import translate
    except ImportError:
        return None
    return translate


def offline_translation(text, source, target):
    if not source or not _argos():
        return None
    languages = {lang.code: lang for lang in _argos().get_installed_languages()}
    if source not in languages or target not in languages:
        return None
    pair = languages[source].get_translation(languages[target])
    return pair.translate(text) if pair else None
