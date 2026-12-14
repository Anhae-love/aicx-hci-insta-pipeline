#!/usr/bin/env python3
"""
reels_maker.py — LOOK 클립 여러 개를 9:16 릴스 한 편으로 자동 편집

하는 일
  1) 클립마다 1080x1920(9:16), 30fps로 맞추고 원하는 길이로 자름
  2) 자막을 얹음: 제목(title), LOOK 번호(label, 빈 문자열이면 생략), 하단 안내(cta, 비우면 생략)
     - style.title_y: 제목 높이(화면 비율, 예 0.72) / 없으면 title_top(px)
     - style.stroke: 0이면 테두리 없음 / style.shadow: true면 연한 그림자
  3) 클립 사이 전환(transition, 예 slideleft 0.3초)으로 이어 붙여 mp4 하나로 만듦
  4) (선택) 배경음악을 깔아 줌 — 인스타 유행 음원을 쓸 거면 비워 두고 앱에서 붙이세요

버전: v3 (2026-12-07) — 테두리 없음·그림자·제목 높이 비율·LOOK 번호/CTA 생략 지원

필요한 것
  - Python 3.9 이상, pip install pillow
  - ffmpeg (윈도우: winget install ffmpeg / 맥: brew install ffmpeg)

사용법
  python reels_maker.py project.json
"""
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 1080, 1920, 30

# 운영체제별로 흔히 깔려 있는 굵은 한글 폰트 후보
FONT_CANDIDATES = [
    # Windows
    "C:/Windows/Fonts/malgunbd.ttf",
    "C:/Windows/Fonts/malgun.ttf",
    # macOS
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/Library/Fonts/AppleSDGothicNeo.ttc",
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothicExtraBold.ttf",
]


def find_font(user_font):
    if user_font:
        if Path(user_font).exists():
            return user_font
        sys.exit(f"[오류] 폰트 파일을 찾을 수 없어요: {user_font}")
    for f in FONT_CANDIDATES:
        if Path(f).exists():
            return f
    sys.exit("[오류] 한글 폰트를 못 찾았어요. project.json 의 \"font\" 에 .ttf/.otf 경로를 적어 주세요.")


def load_font(path, size):
    # .ttc 는 여러 폰트가 묶인 파일이라 한국어(KR) 폰트 번호를 골라야 함
    if path.lower().endswith(".ttc"):
        for idx in range(0, 12):
            try:
                font = ImageFont.truetype(path, size, index=idx)
            except OSError:
                break
            name = " ".join(font.getname())
            if "KR" in name or "Korean" in name or "Gothic" in name:
                return font
        return ImageFont.truetype(path, size, index=0)
    return ImageFont.truetype(path, size)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-2000:])
        sys.exit(f"[오류] ffmpeg 실행 실패: {' '.join(cmd[:6])} ...")
    return r


def probe_duration(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)])
    return float(r.stdout.strip())


def has_audio(path):
    r = run(["ffprobe", "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0", str(path)])
    return bool(r.stdout.strip())


def draw_text_block(draw, lines, font, y, align, stroke, x_margin=40, line_gap=14, shadow=None):
    """여러 줄 흰 글씨. stroke>0 이면 검은 테두리, shadow 레이어가 있으면 그 위치에 부드러운 그림자. 아래쪽 y 를 돌려줌."""
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font, stroke_width=stroke)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if align == "center":
            x = (W - tw) // 2
        elif align == "right":
            x = W - tw - x_margin
        else:
            x = x_margin
        if shadow is not None:
            shadow.text((x - bbox[0], y - bbox[1] + 3), line, font=font, fill=(0, 0, 0, 120))
        draw.text((x - bbox[0], y - bbox[1]), line, font=font, fill="white",
                  stroke_width=stroke, stroke_fill="black")
        y += th + line_gap
    return y


def fit_lines(draw, lines, font_path, size, stroke, max_w):
    """줄이 화면 밖으로 넘치면 글씨 크기를 줄여서 맞춤 (레퍼런스 영상처럼 잘리지 않게)."""
    while size > 30:
        font = load_font(font_path, size)
        widest = max(draw.textbbox((0, 0), l, font=font, stroke_width=stroke)[2] for l in lines)
        if widest <= max_w:
            return font
        size -= 4
    return load_font(font_path, size)


def make_overlay(out_png, title_lines, look_text, cfg, font_path):
    from PIL import ImageFilter
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    st = cfg.get("style", {})
    stroke = st.get("stroke", 6)
    sh_img = Image.new("RGBA", (W, H), (0, 0, 0, 0)) if st.get("shadow", False) else None
    sh = ImageDraw.Draw(sh_img) if sh_img is not None else None

    # 제목 위치: title_y(화면 높이 비율)가 있으면 그 높이, 없으면 title_top(px)
    y = int(H * st["title_y"]) if "title_y" in st else st.get("title_top", 170)
    if title_lines:
        tfont = fit_lines(d, title_lines, font_path, st.get("title_size", 78), stroke, W - 80)
        y = draw_text_block(d, title_lines, tfont, y, "center", stroke, shadow=sh)

    if look_text:
        lfont = load_font(font_path, st.get("look_size", 72))
        ly = y + st.get("look_gap", 70)
        draw_text_block(d, [look_text], lfont, ly, st.get("look_align", "left"), stroke, shadow=sh)

    # 하단 안내 자막 (선택)
    cta = cfg.get("cta")
    if cta:
        cs = st.get("cta_stroke", max(3, stroke - 2) if stroke else 0)
        cfont = fit_lines(d, [cta], font_path, st.get("cta_size", 48), cs, W - 120)
        draw_text_block(d, [cta], cfont, int(H * st.get("cta_y", 0.72)), "center", cs, shadow=sh)

    if sh_img is not None:
        sh_img = sh_img.filter(ImageFilter.GaussianBlur(6))
        img = Image.alpha_composite(sh_img, img)
    img.save(out_png)


def render_clip(src, png, dst, start, dur):
    vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
          f"crop={W}:{H},fps={FPS},setsar=1[base];"
          f"[base][1:v]overlay=0:0:format=auto,format=yuv420p[v]")
    cmd = ["ffmpeg", "-y", "-ss", str(start), "-t", str(dur), "-i", str(src),
           "-loop", "1", "-t", str(dur), "-i", str(png)]
    # 클립마다 소리 유무가 달라도 이어 붙일 수 있게 오디오 형식을 통일 (없으면 무음)
    if has_audio(src):
        cmd += ["-filter_complex", vf, "-map", "[v]", "-map", "0:a:0",
                "-af", "aresample=44100,aformat=channel_layouts=stereo"]
    else:
        cmd += ["-f", "lavfi", "-t", str(dur), "-i", "anullsrc=r=44100:cl=stereo",
                "-filter_complex", vf, "-map", "[v]", "-map", "2:a"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k", "-shortest", str(dst)]
    run(cmd)


def main():
    if len(sys.argv) < 2:
        sys.exit("사용법: python reels_maker.py project.json")
    if not shutil.which("ffmpeg"):
        sys.exit("[오류] ffmpeg 가 설치돼 있지 않아요.")

    cfg_path = Path(sys.argv[1]).resolve()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    base = cfg_path.parent
    font_path = find_font(cfg.get("font"))

    title_lines = cfg.get("title", [])
    if isinstance(title_lines, str):
        title_lines = title_lines.split("\n")
    looks = cfg["looks"]
    default_dur = cfg.get("seconds_per_look", 3.5)
    out = (base / cfg.get("output", "output.mp4")).resolve()

    tmp = Path(tempfile.mkdtemp(prefix="reels_"))
    parts = []
    for i, look in enumerate(looks, 1):
        src = (base / look["clip"]).resolve()
        if not src.exists():
            sys.exit(f"[오류] 클립이 없어요: {src}")
        start = float(look.get("start", 0))
        dur = float(look.get("seconds", default_dur))
        dur = min(dur, probe_duration(src) - start)
        label = look.get("label", f"LOOK {i:02d}")
        png = tmp / f"overlay_{i}.png"
        make_overlay(png, title_lines, label, cfg, font_path)
        part = tmp / f"part_{i}.mp4"
        print(f"  [{i}/{len(looks)}] {src.name} → {label} ({dur:.1f}초)")
        render_clip(src, png, part, start, dur)
        parts.append(part)

    joined = tmp / "joined.mp4"
    trans = cfg.get("transition", "none")
    tdur = float(cfg.get("transition_sec", 0.3))
    if trans != "none" and len(parts) > 1:
        # 룩 사이 전환 효과 (slideleft = 옆으로 휙, fadewhite = 하얗게 번쩍, 그 외 ffmpeg xfade 이름)
        durs = [probe_duration(p) for p in parts]
        fc, prev, acc = [], "[0:v]", durs[0]
        for i in range(1, len(parts)):
            lbl = f"[v{i}]"
            fc.append(f"{prev}[{i}:v]xfade=transition={trans}:duration={tdur}:offset={acc - tdur:.3f}{lbl}")
            prev, acc = lbl, acc + durs[i] - tdur
        cmd = ["ffmpeg", "-y"]
        for p in parts:
            cmd += ["-i", str(p)]
        # 소리는 무음으로 통일 (음원은 업로드할 때 앱에서 붙이기)
        cmd += ["-f", "lavfi", "-t", f"{acc:.3f}", "-i", "anullsrc=r=44100:cl=stereo",
                "-filter_complex", ";".join(fc), "-map", prev, "-map", f"{len(parts)}:a",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(joined)]
        run(cmd)
    else:
        lst = tmp / "list.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
        run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)])

    bgm = cfg.get("bgm")
    if bgm:
        bgm = (base / bgm).resolve()
        run(["ffmpeg", "-y", "-i", str(joined), "-stream_loop", "-1", "-i", str(bgm),
             "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
             "-shortest", str(out)])
    else:
        shutil.copy(joined, out)

    shutil.rmtree(tmp, ignore_errors=True)
    print(f"완성: {out}  (총 {probe_duration(out):.1f}초)")


if __name__ == "__main__":
    main()
