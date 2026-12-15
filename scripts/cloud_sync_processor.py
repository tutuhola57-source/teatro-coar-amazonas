#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
cloud_sync_processor.py
-----------------------
Headless cloud sync processor for Teatro COAR Amazonas.
Executes both locally and in CI/CD (GitHub Actions Ubuntu runner).

Capabilities:
1. --sync-all:
   - Scans 'public/libretos/*.pdf' against 'src/data/obras.json', extracts metadata
     (title, cast/reparto, grade, year, synopsis) and embedded images.
   - Prunes orphan catalog entries whose PDF no longer exists in 'public/libretos/'.
   - Scans 'public/img/obras/*' to link cover ('<slug>.jpg') and scene photos ('<slug>_1.jpg', etc.),
     automatically optimizing images to <=1400px HD.
   - Scans 'public/img/promos/*' to update existing promotion group photos or create new promotion cards
     by year/folder (e.g. '2026-elenco-4to-grado/' with N photos + optional 'info.txt').
   - Scans 'public/img/identidad/*' to update 'public/elenco-principal.png' and 'public/asesor-retrato.jpg'.
2. --baja <target>: Unpublishes an obra, promo, promo photo, identity asset, or image,
   removing all associated files and catalog entries cleanly.
3. --index-file <file>: Targets a specific PDF inside 'public/libretos/'.
"""

import sys
import re
import io
import json
import shutil
import hashlib
import argparse
from pathlib import Path
from datetime import datetime
from collections import Counter

# Ensure UTF-8 output across all platforms
if sys.stdout.encoding != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except (AttributeError, Exception):
        pass

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DATA_JSON = REPO_ROOT / "src" / "data" / "obras.json"
LIBRETOS_DIR = REPO_ROOT / "public" / "libretos"
IMG_OBRAS_DIR = REPO_ROOT / "public" / "img" / "obras"
IMG_PROMOS_DIR = REPO_ROOT / "public" / "img" / "promos"
IMG_IDENTIDAD_DIR = REPO_ROOT / "public" / "img" / "identidad"
PUBLIC_BANNER = REPO_ROOT / "public" / "elenco-principal.png"
PUBLIC_RETRATO = REPO_ROOT / "public" / "asesor-retrato.jpg"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_IMG_DIM = 1400

DEFAULT_COVERS = [
    "https://images.unsplash.com/photo-1507676184212-d03ab07a01bf?auto=format&fit=crop&w=1000&q=80",
    "https://images.unsplash.com/photo-1469488865564-c2de10f69f96?auto=format&fit=crop&w=1000&q=80",
    "https://images.unsplash.com/photo-1514306191717-452ec28c7814?auto=format&fit=crop&w=1000&q=80",
    "https://images.unsplash.com/photo-1460723237483-7a6dc9d0b212?auto=format&fit=crop&w=1000&q=80"
]

SPANISH_MINOR_WORDS = {
    "de", "del", "la", "las", "el", "los", "y", "e", "o", "u",
    "en", "con", "por", "para", "a", "al", "sin", "sobre"
}

IGNORED_STAGE_TOKENS = {
    "ACTO", "ESCENA", "TELON", "TELÓN", "AUDIO", "LUCES", "PAUSA",
    "SILENCIO", "FINAL", "INICIO", "FONDO", "TITULO", "TÍTULO",
    "AUTOR", "SINOPSIS", "GENERO", "GÉNERO", "DURACION", "DURACIÓN",
    "PERSONAJES", "REPARTO", "NOTA", "ACOTACION", "ACOTACIÓN",
    "MUSICA", "MÚSICA", "SONIDO", "CUADRO", "PRÓLOGO", "PROLOGO",
    "EPÍLOGO", "EPILOGO", "FIN", "CORO", "TODOS", "VOZ", "VOCES"
}


def clean_slug(text: str) -> str:
    """Normalizes arbitrary text into a clean URL-safe slug."""
    text = text.lower()
    text = re.sub(r'[áàäâ]', 'a', text)
    text = re.sub(r'[éèëê]', 'e', text)
    text = re.sub(r'[íìïî]', 'i', text)
    text = re.sub(r'[óòöô]', 'o', text)
    text = re.sub(r'[úùüû]', 'u', text)
    text = re.sub(r'[ñ]', 'n', text)
    text = re.sub(r'[^a-z0-9]+', '-', text)
    return text.strip('-')


def smart_title_es(text: str) -> str:
    """Applies natural Spanish title casing (keeps articles/prepositions lowercase mid-title)."""
    words = text.strip().split()
    if not words:
        return ""
    result = []
    after_colon = False
    for idx, word in enumerate(words):
        lower = word.lower()
        if idx == 0 or after_colon or lower not in SPANISH_MINOR_WORDS:
            result.append(word.capitalize())
        else:
            result.append(lower)
        after_colon = word.endswith(":")
    return " ".join(result)


def format_actor_name(raw_actor: str) -> str:
    """Normalizes ALL-CAPS student names (e.g. 'HERRERA VILLEGAS, Ingrid Smart') cleanly."""
    cleaned = re.sub(r'^[\.…·•\-–—:\s]+|[\.…·•\-–—:\s]+$', '', raw_actor).strip()
    if not cleaned:
        return "Elenco COAR Amazonas"
    parts = cleaned.split(",")
    formatted_parts = []
    for part in parts:
        tokens = part.strip().split()
        norm_tokens = [t.capitalize() if t.isupper() and len(t) > 1 else t for t in tokens]
        formatted_parts.append(" ".join(norm_tokens))
    return ", ".join(formatted_parts)


def optimize_image_hd(img_path: Path) -> bool:
    """
    Resizes and optimizes an image in-place to <=1400px HD without bloat.
    Returns True if the file was modified.
    """
    try:
        from PIL import Image, ImageOps
    except ImportError:
        print("[WARN] Pillow not installed; skipping image optimization.")
        return False

    try:
        orig_size = img_path.stat().st_size
        with Image.open(img_path) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            needs_resize = max(w, h) > MAX_IMG_DIM
            needs_compress = orig_size > 450 * 1024

            if not needs_resize and not needs_compress:
                return False

            if needs_resize:
                im.thumbnail((MAX_IMG_DIM, MAX_IMG_DIM), Image.Resampling.LANCZOS)

            ext = img_path.suffix.lower()
            if ext in {".jpg", ".jpeg"}:
                if im.mode != "RGB":
                    im = im.convert("RGB")
                im.save(img_path, "JPEG", quality=85, optimize=True, progressive=True)
            elif ext == ".webp":
                im.save(img_path, "WEBP", quality=85, method=6)
            elif ext == ".png":
                im.save(img_path, "PNG", optimize=True)

            new_size = img_path.stat().st_size
            print(f"[IMG] Optimized {img_path.name}: {w}x{h} -> {im.size[0]}x{im.size[1]} ({orig_size//1024}KB -> {new_size//1024}KB)")
            return True
    except Exception as e:
        print(f"[WARN] Could not optimize image {img_path.name}: {e}")
        return False


def extract_reparto_from_text(first_pages_text: str, full_text: str) -> list:
    """
    Extracts character -> actor pairs from theatrical scripts supporting:
    - Dot-leader cast lists ('Doña Meche…………HERRERA VILLEGAS, Ingrid Smart')
    - Colon/dash cast lists ('SARGENTO CANUTO: Promoción 2024')
    - Inline dialogue cues ('DOÑA MECHE: ¡Silencio!' or standalone 'MATEO')
    """
    reparto = []
    seen_chars = set()

    # 1. Explicit cast block (Personajes / Reparto / Dramatis Personae)
    m_reparto_block = re.search(
        r'(?:PERSONAJES|REPARTO|PARTITURAS?\s+VOCALES?|DRAMATIS\s+PERSONAE)\s*:?\s*([\s\S]*?)(?=(?:\n\s*(?:ACTO|ESCENA|CUADRO|PRÓLOGO|PROLOGO|UNIVERSO|PAUTA|GUION|SINOPSIS)\b|\n\s*[A-ZÁÉÍÓÚÑ]{3,20}\s*:|\n\n\n|$))',
        first_pages_text,
        re.IGNORECASE
    )

    if m_reparto_block:
        block = m_reparto_block.group(1)
        lines = [l.strip() for l in block.split('\n') if l.strip()]
        for l in lines:
            if re.match(r'^(?:ACTO|ESCENA|CUADRO)\b', l, re.IGNORECASE):
                break
            # Match dot-leaders (…… or ....), tabs, or explicit separators (: - – —)
            m_p = re.match(
                r'^(?:[-•*]\s*)?([A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ\s\.\'\"()/]{1,35}?)\s*(?:[\.…·•\-–—]{3,}|\s*[:\-–—]\s*|\t+)\s*(.+)$',
                l
            )
            if m_p:
                raw_char = re.sub(r'[\.…·•\-–—:\s]+$', '', m_p.group(1)).strip()
                raw_actor = m_p.group(2).strip()
                if not raw_char or not raw_actor:
                    continue
                if raw_char.upper() in IGNORED_STAGE_TOKENS:
                    continue
                char_name = smart_title_es(raw_char) if raw_char.isupper() else raw_char
                actor_name = format_actor_name(raw_actor)
                key = clean_slug(char_name)
                if key and key not in seen_chars:
                    seen_chars.add(key)
                    reparto.append({"personaje": char_name, "actor": actor_name})

    # 2. Fallback: detect recurring characters from dialogue cues in full_text
    if not reparto and full_text:
        # Inline dialogue cues: "DOÑA MECHE: ¡Silencio!" or "LUCHO: ..."
        inline_chars = re.findall(
            r'(?:^|\n)\s*([A-ZÁÉÍÓÚÜÑ][A-ZÁÉÍÓÚÜÑ\s]{1,22}?)\s*:',
            full_text
        )
        # Standalone uppercase cues: "\nMATEO\n"
        standalone_chars = re.findall(
            r'\n\s*([A-ZÁÉÍÓÚÜÑ]{3,16})\s*\n',
            full_text
        )
        combined = [c.strip() for c in (inline_chars + standalone_chars) if c.strip()]
        common = Counter(combined).most_common(12)
        for name, count in common:
            upper_name = name.upper()
            if count >= 2 and upper_name not in IGNORED_STAGE_TOKENS and len(upper_name.split()) <= 3:
                char_name = smart_title_es(name)
                key = clean_slug(char_name)
                if key and key not in seen_chars:
                    seen_chars.add(key)
                    reparto.append({
                        "personaje": char_name,
                        "actor": f"Elenco COAR Amazonas ({char_name})"
                    })

    if not reparto:
        reparto = [
            {"personaje": "Rol Principal 1", "actor": "Elenco COAR Amazonas"},
            {"personaje": "Rol Principal 2", "actor": "Elenco COAR Amazonas"}
        ]

    return reparto


def extract_metadata_from_pdf(pdf_path: Path) -> dict:
    """Extracts theatrical catalog metadata from a PDF file."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        num_pages = len(reader.pages)

        full_text = ""
        first_pages_text = ""
        for idx, page in enumerate(reader.pages):
            text = page.extract_text() or ""
            full_text += "\n" + text
            if idx < 4:
                first_pages_text += "\n" + text
    except Exception as e:
        print(f"[WARN] Error reading PDF {pdf_path.name}: {e}")
        num_pages = 1
        full_text = ""
        first_pages_text = ""

    # 1. Título
    titulo = None
    m_title = re.search(r'(?:TÍTULO|OBRA|LIBRETO):\s*([^\n\r]+)', first_pages_text, re.IGNORECASE)
    if m_title:
        titulo = m_title.group(1).strip()
    else:
        lines = [l.strip() for l in first_pages_text.split('\n') if l.strip()]
        for l in lines[:5]:
            # Strip trailing subtitle if PDF concatenated title + description on line 1
            candidate = re.split(r'\s+(?:Esta obra|Obra de creación|Texto dramático|Adaptación)\b', l, maxsplit=1)[0].strip()
            if 4 <= len(candidate) <= 65 and not re.search(r'(?:COAR|COLEGIO|MINEDU|MINISTERIO|PÁGINA|ACTO|ESCENA|PERSONAJES)', candidate, re.IGNORECASE):
                if candidate.isupper() or ":" in candidate or len(candidate.split()) <= 8:
                    titulo = smart_title_es(candidate) if candidate.isupper() else candidate
                    break
        if not titulo:
            clean_stem = re.sub(r'^(?:teatro|libreto|obra)[\-_\s]+', '', pdf_path.stem, flags=re.IGNORECASE)
            titulo = smart_title_es(clean_stem.replace('_', ' ').replace('-', ' '))

    # 2. Autor / Adaptación
    autor = "Elenco de Teatro • COAR Amazonas"
    m_autor = re.search(r'(?:AUTOR|DRAMATURGIA|ADAPTACIÓN|TEXTO DRAMÁTICO BASADO EN):\s*([^\n\r]+)', first_pages_text, re.IGNORECASE)
    if m_autor:
        autor = m_autor.group(1).strip()
    elif re.search(r'creación colectiva', first_pages_text, re.IGNORECASE):
        autor = "Creación Colectiva • Elenco COAR Amazonas"

    # 3. Duración estimada
    duracion = f"{max(15, num_pages * 3)} min"
    m_dur = re.search(r'(?:DURACIÓN|TIEMPO ESCÉNICO):\s*([^\n\r]+)', first_pages_text, re.IGNORECASE)
    if m_dur:
        duracion = m_dur.group(1).strip()

    # 4. Grado y Año
    anio = str(datetime.now().year)
    m_anio = re.search(r'\b(202[0-9])\b', first_pages_text)
    if m_anio:
        anio = m_anio.group(1)

    grado = "4.° y 5.° de Secundaria"
    m_grado = re.search(r'(\d+)[.°ºtoer]+\s*(?:y\s*(\d+)[.°ºtoer]+\s*)?(?:Grado|de Secundaria)', first_pages_text, re.IGNORECASE)
    if m_grado:
        if m_grado.group(2):
            grado = f"{m_grado.group(1)}.° y {m_grado.group(2)}.° de Secundaria"
        else:
            grado = f"{m_grado.group(1)}.° de Secundaria"

    # 5. Detección de Personajes / Reparto
    reparto = extract_reparto_from_text(first_pages_text, full_text)

    # 6. Sinopsis argumental
    m_sin = re.search(
        r'(?:SINOPSIS|ARGUMENTO|RESUMEN):\s*([\s\S]*?)(?=\n\s*(?:PERSONAJES|REPARTO|ACTO|ESCENA|GÉNERO|DURACIÓN)\b|\n\n)',
        first_pages_text,
        re.IGNORECASE
    )
    if m_sin:
        sinopsis = " ".join(m_sin.group(1).split())
    else:
        char_names = [r["personaje"] for r in reparto if not r["personaje"].startswith("Rol Principal")][:5]
        if char_names:
            chars_str = ", ".join(char_names[:-1]) + f" y {char_names[-1]}" if len(char_names) > 1 else char_names[0]
            sinopsis = (
                f"Puesta en escena de '{titulo}' ({anio}), montaje teatral desarrollado por estudiantes de "
                f"{grado} del COAR Amazonas con los personajes de {chars_str}. "
                f"Incluye libreto íntegro y acotaciones escénicas para ensayos."
            )
        else:
            sinopsis = (
                f"Puesta en escena y texto dramático de '{titulo}', adaptado y montado por los "
                f"estudiantes del Elenco de Teatro del COAR Amazonas. Libreto íntegro con partitura vocal y "
                f"acotaciones escénicas para ensayos."
            )

    # 7. Género
    genero = "Drama / Creación Colectiva"
    m_gen = re.search(r'(?:GÉNERO):\s*([^\n\r]+)', first_pages_text, re.IGNORECASE)
    if m_gen:
        genero = m_gen.group(1).strip()

    slug = clean_slug(pdf_path.stem)
    try:
        file_size_mb = pdf_path.stat().st_size / (1024 * 1024)
        tamano_str = f"{file_size_mb:.1f} MB" if file_size_mb >= 0.1 else f"{max(1, pdf_path.stat().st_size // 1024)} KB"
    except Exception:
        tamano_str = f"{num_pages} págs"

    extracted_imgs = extract_images_from_pdf(pdf_path, slug)
    portada = extracted_imgs[0] if extracted_imgs else DEFAULT_COVERS[0]
    fotos_escena = extracted_imgs if extracted_imgs else DEFAULT_COVERS[:3]

    return {
        "id": slug,
        "titulo": titulo,
        "autor": autor,
        "anio": anio,
        "grado": grado,
        "genero": genero,
        "duracion": duracion,
        "sinopsis": sinopsis,
        "portada": portada,
        "fotos_escena": fotos_escena,
        "pdf_libreto": f"libretos/{pdf_path.name}",
        "pdf_tamano": f"Libreto PDF ({tamano_str})",
        "reparto": reparto,
        "ficha_tecnica": {
            "direccion": "Profesor Asesor • Taller de Teatro COAR Amazonas",
            "luces": "Esquema escolar de reflectores y contraluces",
            "sonido": "Efectos sonoros y musicalización de escena"
        }
    }


def extract_images_from_pdf(pdf_path: Path, slug: str) -> list:
    """
    Extracts embedded photos from a PDF into public/img/obras/ (with PyMuPDF
    graphic-cover fallback for page 1), respecting existing manual covers.
    Returns list of relative web paths like ['img/obras/<slug>.jpg', ...].
    """
    IMG_OBRAS_DIR.mkdir(parents=True, exist_ok=True)

    existing_manual = [p for p in IMG_OBRAS_DIR.glob(f"{slug}.*") if p.suffix.lower() in IMAGE_EXTS]
    if existing_manual:
        return [f"img/obras/{existing_manual[0].name}"]

    saved_paths = []
    seen_hashes = set()

    # Priority 1: Extract embedded images via pypdf + Pillow
    try:
        from pypdf import PdfReader
        from PIL import Image

        reader = PdfReader(str(pdf_path))
        for page in reader.pages:
            for img_obj in getattr(page, "images", []):
                raw = img_obj.data
                if not raw or len(raw) < 8192:
                    continue
                md5 = hashlib.md5(raw).hexdigest()
                if md5 in seen_hashes:
                    continue
                try:
                    with Image.open(io.BytesIO(raw)) as im:
                        w, h = im.size
                        if w < 200 or h < 200:
                            continue
                        seen_hashes.add(md5)
                        idx = len(saved_paths)
                        if idx >= 10:
                            break
                        out_name = f"{slug}.jpg" if idx == 0 else f"{slug}-{idx}.jpg"
                        out_path = IMG_OBRAS_DIR / out_name
                        rgb = im.convert("RGB") if im.mode != "RGB" else im
                        rgb.save(out_path, "JPEG", quality=90, optimize=True)
                        optimize_image_hd(out_path)
                        saved_paths.append(f"img/obras/{out_name}")
                except Exception:
                    continue
            if len(saved_paths) >= 10:
                break
    except Exception as e:
        print(f"[WARN] Could not inspect embedded PDF images in {pdf_path.name}: {e}")

    if saved_paths:
        print(f"[IMG-PDF] Extracted {len(saved_paths)} embedded image(s) from {pdf_path.name}")
        return saved_paths

    # Priority 2: Graphic cover-page fallback on page 1 via PyMuPDF
    try:
        import fitz
        from PIL import Image

        doc = fitz.open(str(pdf_path))
        if len(doc) > 0:
            pix = doc[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            small = im.resize((100, 100))
            pixels = list(small.getdata())
            white_count = sum(1 for r, g, b in pixels if r > 240 and g > 240 and b > 240)
            white_ratio = white_count / len(pixels)
            if white_ratio < 0.85:
                out_path = IMG_OBRAS_DIR / f"{slug}.jpg"
                im.save(out_path, "JPEG", quality=90, optimize=True)
                optimize_image_hd(out_path)
                print(f"[IMG-PDF] Rendered illustrated cover page from {pdf_path.name} (white={white_ratio:.0%})")
                return [f"img/obras/{slug}.jpg"]
    except Exception as e:
        print(f"[WARN] PyMuPDF cover fallback skipped for {pdf_path.name}: {e}")

    return []


def load_data() -> dict:
    if not DATA_JSON.exists():
        raise FileNotFoundError(f"Missing data file: {DATA_JSON}")
    with open(DATA_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


def save_data(data: dict):
    with open(DATA_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"[OK] Updated {DATA_JSON.relative_to(REPO_ROOT)}")


def find_matching_obra(slug: str, obras: list):
    """Matches an image/PDF slug against obra['id'] or clean_slug(obra['titulo'])."""
    for o in obras:
        if o["id"] == slug or clean_slug(o["titulo"]) == slug:
            return o
    for o in obras:
        t_slug = clean_slug(o["titulo"])
        if slug in o["id"] or o["id"] in slug or slug in t_slug or t_slug in slug:
            return o
    return None


def cleanup_obra_assets(obra: dict, remaining_obras: list):
    """Deletes PDF and extracted/linked images of a removed obra if not shared with remaining obras."""
    in_use_imgs = set()
    for o in remaining_obras:
        if o.get("portada"):
            in_use_imgs.add(o["portada"])
        for f in o.get("fotos_escena", []):
            in_use_imgs.add(f)

    # 1. Remove PDF file(s)
    candidate_pdfs = {
        LIBRETOS_DIR / f"{obra['id']}.pdf",
        LIBRETOS_DIR / Path(obra.get("pdf_libreto", "")).name
    }
    for p in candidate_pdfs:
        if p.exists() and p.is_file():
            try:
                p.unlink()
                print(f"[OK] Deleted PDF file: {p.name}")
            except Exception as e:
                print(f"[WARN] Could not delete PDF {p.name}: {e}")

    # 2. Remove referenced images in public/img/obras/
    candidate_rel_imgs = set()
    if obra.get("portada", "").startswith("img/obras/"):
        candidate_rel_imgs.add(obra["portada"])
    for rel in obra.get("fotos_escena", []):
        if rel.startswith("img/obras/"):
            candidate_rel_imgs.add(rel)

    for rel in candidate_rel_imgs:
        if rel in in_use_imgs:
            continue
        img_file = REPO_ROOT / "public" / rel
        if img_file.exists() and img_file.is_file():
            try:
                img_file.unlink()
                print(f"[OK] Deleted obra image: {rel}")
            except Exception as e:
                print(f"[WARN] Could not delete image {rel}: {e}")

    # 3. Remove any residual <slug>.* or <slug>-<n>.* in public/img/obras/
    if IMG_OBRAS_DIR.exists():
        slug = obra["id"]
        for p in list(IMG_OBRAS_DIR.iterdir()):
            if not p.is_file():
                continue
            rel = f"img/obras/{p.name}"
            if rel in in_use_imgs:
                continue
            stem_slug = clean_slug(p.stem)
            if stem_slug == slug or re.match(rf'^{re.escape(slug)}-(?:escena-)?\d+$', stem_slug):
                try:
                    p.unlink()
                    print(f"[OK] Deleted residual obra image: {rel}")
                except Exception as e:
                    print(f"[WARN] Could not delete residual image {rel}: {e}")


def sync_obras_images(data: dict) -> bool:
    """
    Scans public/img/obras/*, optimizes images, and links covers ('<slug>.jpg')
    and scene gallery photos ('<slug>_1.jpg', '<slug>_2.jpg', etc.) to obras.json.
    """
    if not IMG_OBRAS_DIR.exists():
        return False

    img_files = sorted([p for p in IMG_OBRAS_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS])
    if not img_files:
        return False

    changed = False
    grouped = {}

    for p in img_files:
        if optimize_image_hd(p):
            changed = True

        stem_slug = clean_slug(p.stem)
        m_scene = re.match(r'^(.+?)-(?:escena-)?(\d+)$', stem_slug)
        if m_scene:
            base_slug = m_scene.group(1)
            idx = int(m_scene.group(2))
            grouped.setdefault(base_slug, {"cover": None, "scenes": []})["scenes"].append((idx, p))
        else:
            grouped.setdefault(stem_slug, {"cover": None, "scenes": []})["cover"] = p

    obras = data.get("obras", [])
    for base_slug, assets in grouped.items():
        obra = find_matching_obra(base_slug, obras)
        if not obra:
            print(f"[WARN] Image '{base_slug}' in public/img/obras/ did not match any obra in catalog.")
            continue

        if assets["cover"]:
            rel_cover = f"img/obras/{assets['cover'].name}"
            if obra.get("portada") != rel_cover:
                obra["portada"] = rel_cover
                print(f"[OK] Linked cover '{rel_cover}' -> '{obra['titulo']}'")
                changed = True

        if assets["scenes"]:
            scenes_sorted = [f"img/obras/{p.name}" for _, p in sorted(assets["scenes"], key=lambda x: x[0])]
            if assets["cover"]:
                rel_cover = f"img/obras/{assets['cover'].name}"
                if rel_cover not in scenes_sorted:
                    scenes_sorted.insert(0, rel_cover)
            if obra.get("fotos_escena") != scenes_sorted:
                obra["fotos_escena"] = scenes_sorted
                print(f"[OK] Linked {len(scenes_sorted)} scene photo(s) -> '{obra['titulo']}'")
                changed = True
        elif assets["cover"]:
            rel_cover = f"img/obras/{assets['cover'].name}"
            current_scenes = obra.get("fotos_escena", [])
            if not current_scenes or all("unsplash.com" in s for s in current_scenes):
                if current_scenes != [rel_cover]:
                    obra["fotos_escena"] = [rel_cover]
                    changed = True

    return changed


def sync_identity_assets() -> bool:
    """
    Processes banner and advisor portrait images in public/img/identidad/,
    deduplicating stale extensions and writing public/elenco-principal.png and public/asesor-retrato.jpg.
    """
    if not IMG_IDENTIDAD_DIR.exists():
        return False

    from PIL import Image, ImageOps
    changed = False

    banners = []
    retratos = []
    for p in IMG_IDENTIDAD_DIR.iterdir():
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        stem = clean_slug(p.stem)
        if any(stem.startswith(pref) for pref in ("banner", "hero", "elenco-principal")):
            banners.append(p)
        elif any(stem.startswith(pref) for pref in ("retrato", "asesor")):
            retratos.append(p)

    # Keep only the most recently modified file per identity role
    for group in (banners, retratos):
        if len(group) > 1:
            group.sort(key=lambda x: x.stat().st_mtime, reverse=True)
            for stale in group[1:]:
                stale.unlink()
                print(f"[OK] Removed duplicate identity asset: {stale.name}")
                changed = True

    if banners:
        p = banners[0]
        try:
            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                if max(im.size) > 1920:
                    im.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                im.save(PUBLIC_BANNER, "PNG", optimize=True)
            print(f"[OK] Updated Hero banner from {p.name} -> public/elenco-principal.png")
            changed = True
        except Exception as e:
            print(f"[WARN] Failed processing banner {p.name}: {e}")

    if retratos:
        p = retratos[0]
        try:
            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                if max(im.size) > 1536:
                    im.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
                im.save(PUBLIC_RETRATO, "JPEG", quality=92, subsampling=0, optimize=True)
            print(f"[OK] Updated Advisor portrait from {p.name} -> public/asesor-retrato.jpg")
            changed = True
        except Exception as e:
            print(f"[WARN] Failed processing portrait {p.name}: {e}")

    return changed


def parse_promo_info_txt(txt_path: Path) -> dict:
    """Parses optional info.txt inside a promo subfolder."""
    raw = txt_path.read_text(encoding="utf-8").strip()
    info = {}
    for key, field in [
        ("NOMBRE", "nombre"),
        ("TITULO", "nombre"),
        ("TÍTULO", "nombre"),
        ("PERIODO", "periodo"),
        ("DESCRIPCION", "descripcion"),
        ("DESCRIPCIÓN", "descripcion")
    ]:
        m = re.search(rf'^{key}:\s*(.+)$', raw, re.IGNORECASE | re.MULTILINE)
        if m:
            info[field] = m.group(1).strip()
    if not info and raw:
        info["descripcion"] = raw
    return info


def sync_promos_images(data: dict) -> bool:
    """
    Scans public/img/promos/<promo_slug>/ subfolders (and flat files),
    optimizes all photos to <=1400px HD, and updates or creates promotion
    cards with multi-photo galleries in integrantes_historicos.
    """
    if not IMG_PROMOS_DIR.exists():
        return False

    changed = False
    promos = data.setdefault("integrantes_historicos", [])

    subdirs = sorted([d for d in IMG_PROMOS_DIR.iterdir() if d.is_dir()])
    for subdir in subdirs:
        promo_id = clean_slug(subdir.name)
        imgs = sorted([p for p in subdir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS])
        if not imgs:
            continue

        for p in imgs:
            if optimize_image_hd(p):
                changed = True

        cover = next((p for p in imgs if clean_slug(p.stem) == "portada"), imgs[0])
        rel_cover = f"img/promos/{subdir.name}/{cover.name}"
        rel_fotos = [f"img/promos/{subdir.name}/{p.name}" for p in imgs]
        if rel_cover in rel_fotos:
            rel_fotos.remove(rel_cover)
        rel_fotos.insert(0, rel_cover)

        info = {}
        for txt_name in ("info.txt", "descripcion.txt"):
            txt_p = subdir / txt_name
            if txt_p.exists():
                info = parse_promo_info_txt(txt_p)
                break

        m_year = re.search(r'(20[2-3]\d)', subdir.name)
        year = m_year.group(1) if m_year else str(datetime.now().year)

        matched = next((item for item in promos if item.get("id") == promo_id), None)
        if not matched:
            matched = next(
                (item for item in promos if not item.get("id") and year in item.get("nombre", "")),
                None
            )
        if not matched:
            matched = next(
                (item for item in promos if not item.get("id") and year in item.get("periodo", "")),
                None
            )

        if matched:
            if matched.get("id") != promo_id:
                matched["id"] = promo_id
                changed = True
            if matched.get("foto") != rel_cover:
                matched["foto"] = rel_cover
                changed = True
            if matched.get("fotos") != rel_fotos:
                matched["fotos"] = rel_fotos
                changed = True
            for k in ("nombre", "periodo", "descripcion"):
                if info.get(k) and matched.get(k) != info[k]:
                    matched[k] = info[k]
                    changed = True
            if changed:
                print(f"[OK] Synced promo '{matched['nombre']}' ({len(rel_fotos)} photo(s))")
        else:
            pretty_name = info.get("nombre") or f"Elenco {smart_title_es(subdir.name.replace('_', ' ').replace('-', ' '))}"
            new_promo = {
                "id": promo_id,
                "nombre": pretty_name,
                "periodo": info.get("periodo") or year,
                "descripcion": info.get("descripcion") or f"Integrantes del Taller de Teatro & Creación Escénica ({year}) del COAR Amazonas.",
                "foto": rel_cover,
                "fotos": rel_fotos
            }
            promos.insert(0, new_promo)
            print(f"[OK] Created new promo card: '{pretty_name}' ({len(rel_fotos)} photo(s))")
            changed = True

    flat_imgs = sorted([p for p in IMG_PROMOS_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS])
    for p in flat_imgs:
        if optimize_image_hd(p):
            changed = True
        m_year = re.search(r'(20[2-3]\d)', p.stem)
        year = m_year.group(1) if m_year else None
        promo_id = clean_slug(p.stem)
        rel_foto = f"img/promos/{p.name}"
        matched = next(
            (item for item in promos if item.get("id") == promo_id or (year and not item.get("id") and (year in item.get("nombre", "") or year in item.get("periodo", "")))),
            None
        )
        if matched:
            if matched.get("foto") != rel_foto:
                matched["foto"] = rel_foto
                matched["fotos"] = [rel_foto]
                changed = True
        else:
            promos.insert(0, {
                "id": promo_id,
                "nombre": f"Elenco Promoción {year}" if year else smart_title_es(p.stem.replace("_", " ")),
                "periodo": year or str(datetime.now().year),
                "descripcion": f"Integrantes del Taller de Teatro & Creación Escénica de la Promoción {year or ''} del COAR Amazonas.",
                "foto": rel_foto,
                "fotos": [rel_foto]
            })
            changed = True

    return changed


def ejecutar_baja(target: str, data: dict) -> bool:
    """Removes an obra, promo, promo photo, identity asset, or image and deletes all associated files."""
    raw_target = target.strip().replace("\\", "/").lstrip("/")
    changed = False

    if "/" in raw_target:
        raw_parts = raw_target.split("/")
        parts = [clean_slug(x) if i < len(raw_parts) - 1 else x for i, x in enumerate(raw_parts)]
        scope = parts[0]

        if scope == "promos" and len(parts) == 2:
            promo_slug = clean_slug(parts[1])
            promo_dir = IMG_PROMOS_DIR / promo_slug
            if promo_dir.exists() and promo_dir.is_dir():
                shutil.rmtree(promo_dir)
                print(f"[OK] Deleted promo folder: promos/{promo_slug}")
                changed = True
            promos = data.get("integrantes_historicos", [])
            for item in list(promos):
                if item.get("id") == promo_slug or promo_slug in clean_slug(item.get("nombre", "")):
                    promos.remove(item)
                    print(f"[OK] Removed promo card: '{item['nombre']}'")
                    changed = True
            return changed

        if scope == "promos" and len(parts) >= 3:
            promo_slug = clean_slug(parts[1])
            file_name = parts[2]
            promo_dir = IMG_PROMOS_DIR / promo_slug
            file_path = promo_dir / file_name
            if file_path.exists() and file_path.is_file():
                file_path.unlink()
                print(f"[OK] Deleted promo file: promos/{promo_slug}/{file_name}")
                changed = True

            rel = f"img/promos/{promo_slug}/{file_name}"
            promos = data.get("integrantes_historicos", [])
            for item in list(promos):
                if item.get("id") == promo_slug or rel == item.get("foto") or rel in item.get("fotos", []):
                    remaining = [f for f in item.get("fotos", []) if f != rel]
                    if remaining:
                        item["fotos"] = remaining
                        if item.get("foto") == rel:
                            item["foto"] = remaining[0]
                    else:
                        promos.remove(item)
                        print(f"[OK] Removed empty promo card: '{item['nombre']}'")
                    changed = True

            # Clean empty promo directory if no images left
            if promo_dir.exists() and promo_dir.is_dir():
                leftover_imgs = [p for p in promo_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
                if not leftover_imgs:
                    shutil.rmtree(promo_dir)
                    print(f"[OK] Removed empty promo directory: promos/{promo_slug}")
                    changed = True
            return changed

        if scope == "identidad":
            file_name = parts[1]
            file_path = IMG_IDENTIDAD_DIR / file_name
            if file_path.exists() and file_path.is_file():
                file_path.unlink()
                print(f"[OK] Deleted identity staging file: {file_name}")
                changed = True

            # Also remove compiled public asset if no active file of that role remains
            stem = clean_slug(Path(file_name).stem)
            remaining_files = [p for p in IMG_IDENTIDAD_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS] if IMG_IDENTIDAD_DIR.exists() else []
            if any(stem.startswith(pref) for pref in ("banner", "hero", "elenco-principal")):
                has_other_banner = any(clean_slug(p.stem).startswith(("banner", "hero", "elenco-principal")) for p in remaining_files)
                if not has_other_banner and PUBLIC_BANNER.exists():
                    PUBLIC_BANNER.unlink()
                    print("[OK] Removed compiled public/elenco-principal.png")
                    changed = True
            elif any(stem.startswith(pref) for pref in ("retrato", "asesor")):
                has_other_retrato = any(clean_slug(p.stem).startswith(("retrato", "asesor")) for p in remaining_files)
                if not has_other_retrato and PUBLIC_RETRATO.exists():
                    PUBLIC_RETRATO.unlink()
                    print("[OK] Removed compiled public/asesor-retrato.jpg")
                    changed = True
            return changed

        if scope == "obras":
            file_name = parts[1]
            img_path = IMG_OBRAS_DIR / file_name
            if img_path.exists() and img_path.is_file():
                rel = f"img/obras/{file_name}"
                img_path.unlink()
                print(f"[OK] Deleted obra image: {rel}")
                changed = True
                for o in data.get("obras", []):
                    if rel in o.get("fotos_escena", []):
                        o["fotos_escena"] = [f for f in o["fotos_escena"] if f != rel]
                    if o.get("portada") == rel:
                        o["portada"] = o["fotos_escena"][0] if o.get("fotos_escena") else DEFAULT_COVERS[0]
                    if not o.get("fotos_escena"):
                        o["fotos_escena"] = [o["portada"]]
            return changed

        if scope == "libretos":
            pdf_name = parts[1]
            direct_pdf = LIBRETOS_DIR / pdf_name
            if direct_pdf.exists() and direct_pdf.is_file():
                direct_pdf.unlink()
                print(f"[OK] Deleted PDF file: {pdf_name}")
                changed = True
            raw_target = Path(pdf_name).stem

    target_clean = clean_slug(re.sub(r'^(?:baja|eliminar|quitar)[\-_\s]*', '', raw_target, flags=re.IGNORECASE))
    print(f"[INFO] Processing baja for: '{target}' (clean: '{target_clean}')")

    # 1. Check if target matches an image in public/img/obras/ or public/img/promos/
    for img_dir in [IMG_OBRAS_DIR, IMG_PROMOS_DIR]:
        if not img_dir.exists():
            continue
        for p in list(img_dir.iterdir()):
            if p.is_file() and (clean_slug(p.stem) == target_clean or target_clean in clean_slug(p.stem)):
                rel = f"img/{img_dir.name}/{p.name}"
                p.unlink()
                print(f"[OK] Deleted image file: {rel}")
                changed = True
                for o in data.get("obras", []):
                    if o.get("portada") == rel:
                        o["portada"] = DEFAULT_COVERS[0]
                    if rel in o.get("fotos_escena", []):
                        o["fotos_escena"] = [f for f in o["fotos_escena"] if f != rel] or DEFAULT_COVERS[:2]

    # 2. Check if target matches a promo card
    m_year = re.search(r'(20[2-3]\d)', target_clean)
    if m_year and ("promo" in target_clean or target_clean == m_year.group(1)):
        year = m_year.group(1)
        promos = data.get("integrantes_historicos", [])
        for item in list(promos):
            if year in item.get("nombre", "") or year in item.get("periodo", ""):
                promos.remove(item)
                print(f"[OK] Removed promo card: '{item['nombre']}'")
                changed = True

    # 3. Check if target matches an obra (removes JSON entry + PDF + cover/scene images)
    found_obra = find_matching_obra(target_clean, data.get("obras", []))
    if found_obra and ("promo" not in target_clean):
        print(f"[OK] Removing from catalog: '{found_obra['titulo']}' (id: {found_obra['id']})")
        data["obras"].remove(found_obra)
        cleanup_obra_assets(found_obra, data.get("obras", []))
        changed = True

    if not changed:
        print(f"[WARN] No catalog entry or image matched target: '{target}'")

    return changed


def sync_catalog(data: dict, target_pdf: Path = None, prune_orphans: bool = True) -> bool:
    """
    Scans public/libretos/*.pdf, indexes new PDFs into obras.json, refreshes generic
    reparto/covers when improved, and prunes entries whose PDF no longer exists on disk.
    """
    LIBRETOS_DIR.mkdir(parents=True, exist_ok=True)
    changed = False

    # 1. Prune orphan catalog entries whose PDF is missing from public/libretos/
    if prune_orphans and not target_pdf:
        obras = data.get("obras", [])
        for obra in list(obras):
            rel_pdf = obra.get("pdf_libreto", "")
            pdf_file = REPO_ROOT / "public" / rel_pdf if rel_pdf else (LIBRETOS_DIR / f"{obra['id']}.pdf")
            if not pdf_file.exists():
                print(f"[INFO] Pruning orphan obra without PDF on disk: '{obra['titulo']}' ({rel_pdf})")
                obras.remove(obra)
                cleanup_obra_assets(obra, obras)
                changed = True

    existing_ids = {o["id"]: o for o in data.get("obras", [])}
    existing_pdfs = {Path(o.get("pdf_libreto", "")).name: o for o in data.get("obras", [])}

    if target_pdf:
        pdf_files = [target_pdf] if target_pdf.exists() else []
    else:
        pdf_files = sorted(list(LIBRETOS_DIR.glob("*.pdf")))

    for pdf_path in pdf_files:
        slug = clean_slug(pdf_path.stem)
        if slug in existing_ids or pdf_path.name in existing_pdfs:
            existing_obra = existing_ids.get(slug) or existing_pdfs.get(pdf_path.name)
            if not existing_obra:
                continue

            # Upgrade generic Unsplash cover if PDF has images
            if "unsplash.com" in existing_obra.get("portada", ""):
                extracted = extract_images_from_pdf(pdf_path, existing_obra["id"])
                if extracted:
                    existing_obra["portada"] = extracted[0]
                    existing_obra["fotos_escena"] = extracted
                    print(f"[OK] Upgraded generic cover from PDF images -> '{existing_obra['titulo']}'")
                    changed = True

            # Upgrade fallback placeholder reparto ("Rol Principal 1") if parser now detects real cast
            cur_rep = existing_obra.get("reparto", [])
            if cur_rep and cur_rep[0].get("personaje") == "Rol Principal 1":
                refreshed = extract_metadata_from_pdf(pdf_path)
                if refreshed["reparto"] and refreshed["reparto"][0].get("personaje") != "Rol Principal 1":
                    existing_obra["reparto"] = refreshed["reparto"]
                    existing_obra["titulo"] = refreshed["titulo"]
                    existing_obra["grado"] = refreshed["grado"]
                    existing_obra["sinopsis"] = refreshed["sinopsis"]
                    print(f"[OK] Upgraded cast & metadata -> '{existing_obra['titulo']}' ({len(refreshed['reparto'])} roles)")
                    changed = True
            continue

        print(f"[INFO] New PDF detected without catalog entry: {pdf_path.name}")
        new_meta = extract_metadata_from_pdf(pdf_path)
        data["obras"].insert(0, new_meta)
        existing_ids[new_meta["id"]] = new_meta
        existing_pdfs[pdf_path.name] = new_meta
        print(f"[OK] Indexed new obra: '{new_meta['titulo']}' (id: {new_meta['id']})")
        changed = True

    return changed


def main():
    parser = argparse.ArgumentParser(description="Headless Cloud Sync Processor for Teatro COAR Amazonas")
    parser.add_argument("--sync-all", action="store_true", help="Sync all PDFs and images with obras.json")
    parser.add_argument("--baja", type=str, default="", help="Unpublish an obra, promo, or image by slug, ID, year, or title")
    parser.add_argument("--index-file", type=str, default="", help="Index a specific PDF file inside public/libretos/")
    parser.add_argument("--no-prune", action="store_true", help="Skip pruning catalog entries missing their PDF on disk")
    args = parser.parse_args()

    data = load_data()
    changed = False

    if args.baja:
        for t in [x.strip() for x in args.baja.split(",") if x.strip()]:
            if ejecutar_baja(t, data):
                changed = True

    if args.index_file:
        target = LIBRETOS_DIR / args.index_file
        if target.exists():
            if sync_catalog(data, target_pdf=target, prune_orphans=False):
                changed = True
        else:
            print(f"[ERROR] Target PDF file does not exist: {target}")

    if args.sync_all or (not args.baja and not args.index_file):
        if sync_catalog(data, prune_orphans=not args.no_prune):
            changed = True
        if sync_obras_images(data):
            changed = True
        if sync_promos_images(data):
            changed = True
        if sync_identity_assets():
            changed = True

    if changed:
        save_data(data)
        print("[SYNC_CHANGED] Changes detected and saved.")
    else:
        print("[NO_CHANGE] Catalog is already synchronized.")


if __name__ == "__main__":
    main()
