#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
cloud_sync_processor.py
-----------------------
Headless cloud sync processor for Teatro COAR Amazonas.
Executes both locally and in CI/CD (GitHub Actions Ubuntu runner).

Capabilities:
1. --sync-all:
   - Scans 'public/libretos/*.pdf' against 'src/data/obras.json' and extracts metadata.
   - Scans 'public/img/obras/*' to link cover ('<slug>.jpg') and scene photos ('<slug>_1.jpg', etc.),
     automatically optimizing images to <=1400px HD.
   - Scans 'public/img/promos/*' to update existing promotion group photos or create new promotion cards
     by year (e.g. '2026.jpg', '2027.jpg', plus optional '<stem>.txt' description).
2. --baja <target>: Unpublishes an obra, promo, or image by ID, slug, year, or title.
3. --index-file <file>: Targets a specific PDF inside 'public/libretos/'.
"""

import sys
import re
import io
import json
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

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_IMG_DIM = 1400

DEFAULT_COVERS = [
    "https://images.unsplash.com/photo-1507676184212-d03ab07a01bf?auto=format&fit=crop&w=1000&q=80",
    "https://images.unsplash.com/photo-1469488865564-c2de10f69f96?auto=format&fit=crop&w=1000&q=80",
    "https://images.unsplash.com/photo-1514306191717-452ec28c7814?auto=format&fit=crop&w=1000&q=80",
    "https://images.unsplash.com/photo-1460723237483-7a6dc9d0b212?auto=format&fit=crop&w=1000&q=80"
]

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
            if 4 <= len(l) <= 60 and not re.search(r'(?:COAR|COLEGIO|MINEDU|MINISTERIO|PÁGINA|ACTO|ESCENA)', l, re.IGNORECASE):
                if l.isupper() or ":" in l or len(l.split()) <= 8:
                    titulo = l.title() if l.isupper() else l
                    break
        if not titulo:
            titulo = pdf_path.stem.replace('_', ' ').replace('-', ' ').title()

    # 2. Autor / Adaptación
    autor = "Elenco de Teatro • COAR Amazonas"
    m_autor = re.search(r'(?:AUTOR|DRAMATURGIA|ADAPTACIÓN|DE|TEXTO DRAMÁTICO BASADO EN):\s*([^\n\r]+)', first_pages_text, re.IGNORECASE)
    if m_autor:
        autor = m_autor.group(1).strip()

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
    m_grado = re.search(r'(\d+[.°º]+\s*(?:y\s*\d+[.°º]+\s*)?(?:Grado|de Secundaria))', first_pages_text, re.IGNORECASE)
    if m_grado:
        grado = m_grado.group(1).strip()

    # 5. Detección de Personajes / Reparto
    reparto = []
    m_reparto_block = re.search(
        r'(?:PERSONAJES|REPARTO|PARTITURAS? VOCALES?|DRAMATIS PERSONAE)[\s\S]*?(?=(?:\n\s*(?:ACTO|ESCENA|UNIVERSO|PAUTA|GUION)\b|\n\n\n|$))',
        first_pages_text,
        re.IGNORECASE
    )
    if m_reparto_block:
        block = m_reparto_block.group(0)
        lines = [l.strip() for l in block.split('\n') if l.strip()]
        for l in lines:
            m_p = re.match(r'^(?:[-•*]\s*)?([A-ZÁÉÍÓÚÑ]{3,20})\s*[:\-\—]\s*(.+)$', l)
            if m_p:
                reparto.append({"personaje": m_p.group(1).title(), "actor": m_p.group(2).strip()})

    if not reparto and full_text:
        dialogue_chars = re.findall(r'\n\s*([A-ZÁÉÍÓÚÑ]{3,14})\s*\n', full_text)
        common = Counter(dialogue_chars).most_common(10)
        ignored = {'ACTO', 'ESCENA', 'TELON', 'TELÓN', 'AUDIO', 'LUCES', 'PAUSA', 'SILENCIO', 'FINAL', 'INICIO', 'FONDO'}
        for name, count in common:
            if count >= 3 and name not in ignored:
                reparto.append({"personaje": name.title(), "actor": f"Personaje Principal ({name.title()})"})

    if not reparto:
        reparto = [
            {"personaje": "Rol Principal 1", "actor": "Elenco COAR Amazonas"},
            {"personaje": "Rol Principal 2", "actor": "Elenco COAR Amazonas"}
        ]

    # 6. Sinopsis argumental
    m_sin = re.search(r'(?:SINOPSIS|ARGUMENTO|RESUMEN):\s*([\s\S]*?)(?=\n\s*(?:PERSONAJES|REPARTO|ACTO|ESCENA|GÉNERO|DURACIÓN)\b|\n\n)', first_pages_text, re.IGNORECASE)
    if m_sin:
        sinopsis = " ".join(m_sin.group(1).split())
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
        tamano_str = f"{file_size_mb:.1f} MB" if file_size_mb >= 0.1 else f"{pdf_path.stat().st_size // 1024} KB"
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

    # Priority 1: Do not overwrite if advisor uploaded a manual cover in 04_Portadas_Y_Fotos_Obras
    existing_manual = [p for p in IMG_OBRAS_DIR.glob(f"{slug}.*") if p.suffix.lower() in IMAGE_EXTS]
    if existing_manual:
        return []

    saved_paths = []
    seen_hashes = set()

    # Priority 2: Extract embedded images via pypdf + Pillow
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

    # Priority 3: Graphic cover-page fallback on page 1 via PyMuPDF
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
    """Matches an image slug against obra['id'] or clean_slug(obra['titulo'])."""
    for o in obras:
        if o["id"] == slug or clean_slug(o["titulo"]) == slug:
            return o
    for o in obras:
        t_slug = clean_slug(o["titulo"])
        if slug in o["id"] or o["id"] in slug or slug in t_slug or t_slug in slug:
            return o
    return None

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
    grouped = {}  # base_slug -> {"cover": Path|None, "scenes": [(idx, Path)]}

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
            # Include cover first if available and not already listed
            if assets["cover"]:
                rel_cover = f"img/obras/{assets['cover'].name}"
                if rel_cover not in scenes_sorted:
                    scenes_sorted.insert(0, rel_cover)
            if obra.get("fotos_escena") != scenes_sorted:
                obra["fotos_escena"] = scenes_sorted
                print(f"[OK] Linked {len(scenes_sorted)} scene photo(s) -> '{obra['titulo']}'")
                changed = True
        elif assets["cover"]:
            # If only a custom cover was uploaded and existing fotos_escena are still Unsplash placeholders,
            # ensure cover appears in fotos_escena too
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
    converting and optimizing them to public/elenco-principal.png and public/asesor-retrato.jpg.
    """
    if not IMG_IDENTIDAD_DIR.exists():
        return False

    from PIL import Image, ImageOps
    changed = False

    for p in sorted(IMG_IDENTIDAD_DIR.iterdir()):
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        stem = clean_slug(p.stem)
        try:
            if any(stem.startswith(pref) for pref in ("banner", "hero", "elenco-principal")):
                dest = REPO_ROOT / "public" / "elenco-principal.png"
                with Image.open(p) as im:
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    if max(im.size) > 1920:
                        im.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                    im.save(dest, "PNG", optimize=True)
                print(f"[OK] Updated Hero banner from {p.name} -> public/elenco-principal.png")
                changed = True
            elif any(stem.startswith(pref) for pref in ("retrato", "asesor")):
                dest = REPO_ROOT / "public" / "asesor-retrato.jpg"
                with Image.open(p) as im:
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    if max(im.size) > 1536:
                        im.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
                    im.save(dest, "JPEG", quality=92, subsampling=0, optimize=True)
                print(f"[OK] Updated Advisor portrait from {p.name} -> public/asesor-retrato.jpg")
                changed = True
        except Exception as e:
            print(f"[WARN] Failed processing identity asset {p.name}: {e}")

    return changed

def parse_promo_info_txt(txt_path: Path) -> dict:
    """Parses optional info.txt inside a promo subfolder."""
    raw = txt_path.read_text(encoding="utf-8").strip()
    info = {}
    for key, field in [("NOMBRE", "nombre"), ("TITULO", "nombre"), ("TÍTULO", "nombre"), ("PERIODO", "periodo"), ("DESCRIPCION", "descripcion"), ("DESCRIPCIÓN", "descripcion")]:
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

    # 1. Subfolder-based promos (supports multiple groups per year & multi-photo galleries)
    subdirs = sorted([d for d in IMG_PROMOS_DIR.iterdir() if d.is_dir()])
    for subdir in subdirs:
        promo_id = clean_slug(subdir.name)
        imgs = sorted([p for p in subdir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS])
        if not imgs:
            continue

        for p in imgs:
            if optimize_image_hd(p):
                changed = True

        # Pick cover: portada.* if present, else first image alphabetically
        cover = next((p for p in imgs if clean_slug(p.stem) == "portada"), imgs[0])
        rel_cover = f"img/promos/{subdir.name}/{cover.name}"
        rel_fotos = [f"img/promos/{subdir.name}/{p.name}" for p in imgs]
        # Ensure cover is first in gallery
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

        # Match by exact id first, or legacy promo without id matching year in NOMBRE first (avoids '2024 - 2025' collision)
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
            pretty_name = info.get("nombre") or f"Elenco {subdir.name.replace('_', ' ').replace('-', ' ').title()}"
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

    # 2. Legacy flat files fallback (public/img/promos/2027.jpg)
    flat_imgs = sorted([p for p in IMG_PROMOS_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS])
    for p in flat_imgs:
        if optimize_image_hd(p):
            changed = True
        m_year = re.search(r'(20[2-3]\d)', p.stem)
        year = m_year.group(1) if m_year else None
        promo_id = clean_slug(p.stem)
        rel_foto = f"img/promos/{p.name}"
        matched = next((item for item in promos if item.get("id") == promo_id or (year and not item.get("id") and (year in item.get("nombre", "") or year in item.get("periodo", "")))), None)
        if matched:
            if matched.get("foto") != rel_foto:
                matched["foto"] = rel_foto
                matched["fotos"] = [rel_foto]
                changed = True
        else:
            promos.insert(0, {
                "id": promo_id,
                "nombre": f"Elenco Promoción {year}" if year else p.stem.replace("_", " ").title(),
                "periodo": year or str(datetime.now().year),
                "descripcion": f"Integrantes del Taller de Teatro & Creación Escénica de la Promoción {year or ''} del COAR Amazonas.",
                "foto": rel_foto,
                "fotos": [rel_foto]
            })
            changed = True

    return changed

def ejecutar_baja(target: str, data: dict) -> bool:
    """Removes an obra, promo, promo photo, or image from catalog and deletes its file if found."""
    import shutil
    raw_target = target.strip().replace("\\", "/").lstrip("/")
    changed = False

    # Scoped path support from Mirror Sync: promos/<slug>, promos/<slug>/<file>, obras/<file>, libretos/<file>, identidad/<file>
    if "/" in raw_target:
        parts = [clean_slug(x) if i < len(raw_target.split("/")) - 1 else x for i, x in enumerate(raw_target.split("/"))]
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
            file_path = IMG_PROMOS_DIR / promo_slug / file_name
            if file_path.exists() and file_path.is_file():
                file_path.unlink()
                print(f"[OK] Deleted promo photo: promos/{promo_slug}/{file_name}")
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
            return changed

        if scope == "identidad":
            file_path = IMG_IDENTIDAD_DIR / parts[1]
            if file_path.exists() and file_path.is_file():
                file_path.unlink()
                print(f"[OK] Deleted identity staging file: {parts[1]}")
                changed = True
            return changed

        if scope == "obras":
            raw_target = Path(parts[1]).stem

        if scope == "libretos":
            raw_target = Path(parts[1]).stem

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

    # 3. Check if target matches an obra
    found_obra = find_matching_obra(target_clean, data.get("obras", []))
    if found_obra and ("promo" not in target_clean):
        print(f"[OK] Removing from catalog: '{found_obra['titulo']}' (id: {found_obra['id']})")
        data["obras"].remove(found_obra)
        changed = True

        candidate_pdfs = [
            LIBRETOS_DIR / f"{found_obra['id']}.pdf",
            LIBRETOS_DIR / Path(found_obra.get("pdf_libreto", "")).name
        ]
        for p in candidate_pdfs:
            if p.exists() and p.is_file():
                try:
                    p.unlink()
                    print(f"[OK] Deleted PDF file: {p.name}")
                except Exception as e:
                    print(f"[WARN] Could not delete PDF {p.name}: {e}")

    if not changed:
        print(f"[WARN] No catalog entry or image matched target: '{target}'")

    return changed

def sync_catalog(data: dict, target_pdf: Path = None) -> bool:
    """Scans public/libretos/*.pdf and ensures every PDF is indexed in obras.json."""
    LIBRETOS_DIR.mkdir(parents=True, exist_ok=True)
    existing_ids = {o["id"]: o for o in data.get("obras", [])}
    existing_pdfs = {Path(o.get("pdf_libreto", "")).name: o for o in data.get("obras", [])}

    if target_pdf:
        pdf_files = [target_pdf] if target_pdf.exists() else []
    else:
        pdf_files = sorted(list(LIBRETOS_DIR.glob("*.pdf")))

    skipped_placeholders = {"obra-01.pdf", "obra-02.pdf", "obra-03.pdf"}
    changed = False

    for pdf_path in pdf_files:
        if pdf_path.name in skipped_placeholders and ("obra-02" in existing_ids or "obra-03" in existing_ids):
            continue

        slug = clean_slug(pdf_path.stem)
        if slug in existing_ids or pdf_path.name in existing_pdfs:
            existing_obra = existing_ids.get(slug) or existing_pdfs.get(pdf_path.name)
            if existing_obra and "unsplash.com" in existing_obra.get("portada", ""):
                extracted = extract_images_from_pdf(pdf_path, existing_obra["id"])
                if extracted:
                    existing_obra["portada"] = extracted[0]
                    existing_obra["fotos_escena"] = extracted
                    print(f"[OK] Upgraded generic cover from PDF images -> '{existing_obra['titulo']}'")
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
            if sync_catalog(data, target_pdf=target):
                changed = True
        else:
            print(f"[ERROR] Target PDF file does not exist: {target}")

    if args.sync_all or (not args.baja and not args.index_file):
        if sync_catalog(data):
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
