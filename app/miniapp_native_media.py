"""Only uploaded raster media referenced by the current source question.

No URL fetch, arbitrary paths, SVG/HTML, redirect or exposed filesystem path.
The same-origin consumer receives a bounded image as base64, not a source URL.
"""
import base64
import re
from pathlib import Path
from fastapi import HTTPException

LIMIT=8*1024*1024
MEDIA_PATTERN=re.compile(r"^/quiz-media/([A-Za-z0-9_-]{1,100})/([0-9a-f]{32}\.(?:jpg|jpeg|png|webp))$")


def raster(db_path,campaign,path,include=True):
    match=MEDIA_PATTERN.fullmatch(path) if isinstance(path,str) else None
    if not match or match[1]!=campaign:
        raise HTTPException(409,"quiz_media_unavailable")
    root=(Path(db_path).resolve().parent/"quiz-media").resolve()
    candidate=root/match[1]/match[2]
    try:
        if candidate.resolve(strict=True)!=candidate or not candidate.is_file():
            raise ValueError()
        with candidate.open("rb") as stream:
            content=stream.read(LIMIT+1) if include else stream.read(16)
        if candidate.stat().st_size>LIMIT or not content or len(content)>LIMIT:
            raise ValueError()
        suffix=candidate.suffix
        if suffix in (".jpg",".jpeg") and content.startswith(b"\xff\xd8\xff"):
            mime="image/jpeg"
        elif suffix==".png" and content.startswith(b"\x89PNG\r\n\x1a\n"):
            mime="image/png"
        elif suffix==".webp" and content.startswith(b"RIFF") and content[8:12]==b"WEBP":
            mime="image/webp"
        else:
            raise ValueError()
    except (OSError,ValueError):
        raise HTTPException(409,"quiz_media_unavailable") from None
    return {"mime":mime,"data":base64.b64encode(content).decode("ascii")} if include else None


def question(db_path,campaign,public,include=True):
    value=dict(public)
    path=value.pop("image_path",None)
    kind=value.get("visual_type") or "standard"
    if kind not in {"standard","rebus","photo"} or (kind in {"rebus","photo"} and not path):
        raise HTTPException(409,"quiz_media_unavailable")
    if path:
        image=raster(db_path,campaign,path,include)
        if include:
            value["image"]=image
    section=value.get("section")
    if isinstance(section,dict):
        value["section"]={k:section[k] for k in ("title","theme") if k in section}
    return value
