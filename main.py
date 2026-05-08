import asyncio
import io
import math
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import requests
from PIL import Image, ImageDraw, ImageFont
from playwright.async_api import async_playwright

# =========================
# 설정
# =========================
A4_RATIO = 297 / 210
CANVAS_WIDTH = 3508
MIN_IMAGE_WIDTH = 700
MIN_IMAGE_HEIGHT = 500
MAX_RAW_CANDIDATES = 20
TOP_K_FOR_MANUAL_PICK = 3
REQUEST_TIMEOUT = 15
PREFERRED_BONUS = 1_000_000_000

OUTPUT_PDF_NAME = "20260510_마므레교회 야외예배.pdf"


@dataclass
class Candidate:
    song_title: str
    image_url: str
    source_url: str
    host: str
    width: int
    height: int
    score: int


def normalize_host(url: str) -> str:
    try:
        h = urlparse(url).netloc.lower()
        if h.startswith("www."):
            h = h[4:]
        return h
    except Exception:
        return ""


def is_preferred_host(host: str) -> bool:
    return ("blog.naver.com" in host) or ("tistory.com" in host)


def score_candidate(width: int, height: int, host: str) -> int:
    score = width * height
    if is_preferred_host(host):
        score += PREFERRED_BONUS
    return score


def download_image(url: str) -> Image.Image | None:
    try:
        r = requests.get(
            url,
            timeout=REQUEST_TIMEOUT,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://www.google.com/",
            },
        )
        r.raise_for_status()
        img = Image.open(io.BytesIO(r.content)).convert("RGB")
        if img.width < MIN_IMAGE_WIDTH or img.height < MIN_IMAGE_HEIGHT:
            return None
        return img
    except Exception:
        return None


async def search_candidates(song_title: str) -> list[Candidate]:
    query = f'{song_title} 악보 (site:blog.naver.com OR site:tistory.com)'
    out: list[Candidate] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1440, "height": 2600})
        await page.goto("https://www.google.com/imghp?hl=ko", wait_until="domcontentloaded")

        await page.fill('textarea[name="q"]', query)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(2200)

        for _ in range(5):
            await page.mouse.wheel(0, 2600)
            await page.wait_for_timeout(800)

        thumbs = page.locator("img.rg_i")
        tcount = await thumbs.count()

        for i in range(min(tcount, 70)):
            try:
                thumb = thumbs.nth(i)
                await thumb.click(timeout=1800)
                await page.wait_for_timeout(700)

                # 원본 이미지 URL 후보 찾기
                preview_imgs = page.locator('img[src^="http"]')
                pcount = await preview_imgs.count()

                best_local = None

                for j in range(min(pcount, 30)):
                    node = preview_imgs.nth(j)
                    src = await node.get_attribute("src")
                    if not src:
                        continue
                    if "gstatic.com" in src or "googleusercontent.com" in src:
                        continue

                    # source url 추정 (정밀 100%는 아님)
                    source_url = src
                    anchors = page.locator('a[href^="http"]')
                    acount = await anchors.count()
                    for k in range(min(acount, 30)):
                        href = await anchors.nth(k).get_attribute("href")
                        if not href:
                            continue
                        if ("naver.com" in href) or ("tistory.com" in href):
                            source_url = href
                            break

                    img = download_image(src)
                    if img is None:
                        continue

                    host = normalize_host(source_url)
                    w, h = img.size
                    sc = score_candidate(w, h, host)

                    cand = Candidate(
                        song_title=song_title,
                        image_url=src,
                        source_url=source_url,
                        host=host,
                        width=w,
                        height=h,
                        score=sc,
                    )
                    if best_local is None or cand.score > best_local.score:
                        best_local = cand

                if best_local:
                    out.append(best_local)

                if len(out) >= MAX_RAW_CANDIDATES:
                    break

            except Exception:
                continue

        await browser.close()

    # 중복 제거 + 정렬
    uniq = {}
    for c in out:
        if c.image_url not in uniq or c.score > uniq[c.image_url].score:
            uniq[c.image_url] = c

    ranked = sorted(uniq.values(), key=lambda x: x.score, reverse=True)
    return ranked[:TOP_K_FOR_MANUAL_PICK]


def fit_image(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    w, h = img.size
    r = min(max_w / w, max_h / h)
    return img.resize((int(w * r), int(h * r)), Image.LANCZOS)


def make_canvas(width=CANVAS_WIDTH):
    height = int(width / A4_RATIO)
    return Image.new("RGB", (width, height), "white")


def chunked(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i+n]


def draw_page(song_pair, page_index, header_text, font_regular, font_bold):
    canvas = make_canvas()
    draw = ImageDraw.Draw(canvas)
    W, H = canvas.size

    margin = int(W * 0.03)
    gap = int(W * 0.02)

    header_h = int(H * 0.14) if page_index == 0 else 0
    if page_index == 0:
        draw.text((margin, margin // 2), header_text, fill="black", font=font_bold)
        yline = margin // 2 + int(header_h * 0.55)
        draw.line((margin, yline, W - margin, yline), fill="#999999", width=2)

    content_top = margin + header_h
    content_h = H - content_top - margin
    col_w = (W - margin * 2 - gap) // 2
    title_h = int(content_h * 0.12)
    image_h = content_h - title_h - 12

    for i in range(2):
        x = margin + i * (col_w + gap)
        y = content_top

        if i >= len(song_pair):
            draw.rectangle([x, y, x + col_w, y + content_h], outline="#CCCCCC", width=2)
            continue

        item = song_pair[i]
        title = item["title"]
        img = item["image"]

        draw.rectangle([x, y, x + col_w, y + title_h], outline="black", width=2)
        draw.text((x + 16, y + int(title_h * 0.30)), title, fill="black", font=font_bold)

        iy = y + title_h + 10
        draw.rectangle([x, iy, x + col_w, iy + image_h], outline="black", width=2)

        fitted = fit_image(img, col_w - 20, image_h - 20)
        px = x + (col_w - fitted.width) // 2
        py = iy + (image_h - fitted.height) // 2
        canvas.paste(fitted, (px, py))

    return canvas


def parse_titles(raw: str) -> list[str]:
    parts = re.split(r"[\n,]+", raw)
    return [p.strip() for p in parts if p.strip()]


def choose_candidate(song_title: str, cands: list[Candidate]) -> Candidate | None:
    if not cands:
        return None

    print(f"\n[곡] {song_title}")
    print("후보 목록 (네이버/티스토리 + 해상도 우선 정렬):")
    for i, c in enumerate(cands, 1):
        pref = "우선도메인" if is_preferred_host(c.host) else "일반"
        print(f"  {i}) {c.width}x{c.height} | {pref} | {c.host}")
        print(f"     src: {c.source_url}")

    while True:
        v = input(f"선택 번호 입력 (1~{len(cands)}, 엔터=1번): ").strip()
        if v == "":
            return cands[0]
        if v.isdigit():
            n = int(v)
            if 1 <= n <= len(cands):
                return cands[n - 1]
        print("잘못된 입력입니다. 다시 입력해주세요.")


async def collect_song_images(song_titles: list[str]):
    result = []
    for idx, title in enumerate(song_titles, 1):
        print(f"\n=== [{idx}/{len(song_titles)}] 검색: {title} ===")
        cands = await search_candidates(title)
        chosen = choose_candidate(title, cands)

        if chosen is None:
            print("  -> 후보 없음, 빈 이미지 사용")
            ph = Image.new("RGB", (1400, 1000), "white")
            d = ImageDraw.Draw(ph)
            d.text((50, 50), "이미지 검색 실패", fill="black")
            result.append({"title": title, "image": ph})
            continue

        img = download_image(chosen.image_url)
        if img is None:
            print("  -> 다운로드 실패, 빈 이미지 사용")
            ph = Image.new("RGB", (1400, 1000), "white")
            d = ImageDraw.Draw(ph)
            d.text((50, 50), "이미지 다운로드 실패", fill="black")
            result.append({"title": title, "image": ph})
            continue

        print(f"  -> 선택 완료: {chosen.width}x{chosen.height}, host={chosen.host}")
        result.append({"title": title, "image": img})

    return result


def build_pdf(song_items, header_text, output_pdf):
    font_regular = ImageFont.truetype("fonts/Pretendard-Regular.otf", 42)
    font_bold = ImageFont.truetype("fonts/Pretendard-Bold.otf", 54)

    pages = []
    for page_index, pair in enumerate(chunked(song_items, 2)):
        page = draw_page(pair, page_index, header_text, font_regular, font_bold)
        pages.append(page.convert("RGB"))

    if not pages:
        raise ValueError("곡 목록이 비어 있습니다.")

    pages[0].save(output_pdf, save_all=True, append_images=pages[1:])
    print(f"\n완료: {output_pdf} / 총 {len(pages)}페이지")


async def main():
    print("=== 예배 악보 자동 제작기 ===")
    header_text = input("첫 페이지 상단 문구 입력: ").strip()
    if not header_text:
        header_text = "2026.05.10 마므레교회 야외예배"

    raw = input("곡 제목 입력 (쉼표 또는 줄바꿈 구분): ").strip()
    titles = parse_titles(raw)
    if not titles:
        print("곡 제목이 없습니다.")
        return

    items = await collect_song_images(titles)

    # 요청하신 고정 파일명
    build_pdf(items, header_text, OUTPUT_PDF_NAME)


if __name__ == "__main__":
    asyncio.run(main())
