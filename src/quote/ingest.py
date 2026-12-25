"""取り込み: 【1】見積もり前 の PDF → 【2】見積もり中/<PDF名>/ に移動し、ページ分割・画像化・JSONひな形を作る。

    【2】見積もり中/<PDF名>/
        _original/<PDF名>.pdf     元PDF(そのまま。変更しない)
        <PDF名>_p001.pdf          1ページ=1PDF
        <PDF名>_p001.png          ページ画像(AIが読む/アプリのプレビュー)
        <PDF名>_p001.txt          PDFの文字レイヤー(ベクター図面のみ。無ければ作らない)
        <PDF名>_p001.json         ひな形(事実は空欄 → AI/人が埋める → run.py price で価格)

冪等: 同じPDF(SHA256一致)がすでにあれば何もしない。既存JSONは上書きしない。
"""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from .paths import INBOX, WORK
from .pdf_lock import PDF
from .to_pdf import IMAGE_EXT, safe as image_to_pdf  # noqa: F401

SCHEMA_VERSION = "0.3"
BATCH_AT: Optional[str] = None      # 取り込み1回分の入力日時(ingest_all が決める)


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def skeleton(stem: str, page: int, pdf_name: str, digest: str, tags: list[str], text_chars: int) -> dict:
    """AI が埋める前の空JSON。キーの意味は docs/JSON項目定義.md。"""
    pid = f"{stem}_p{page:03d}"
    return {
        "schema_version": SCHEMA_VERSION,
        "id": pid,
        "source": {"pdf": pdf_name, "page": page, "split_pdf": f"{pid}.pdf", "png": f"{pid}.png",
                   "sha256": digest, "page_tags": tags, "text_layer_chars": text_chars},
        "page_kind": None,            # drawing / assembly_drawing / quote_doc / order_doc / supplier_quote / spec / other
        "quote_target": None,         # 見積対象なら true
        "skip_reason": None,
        "header": {"customer": None, "customer_dept": None, "contact": None, "drawing_owner": None,
                   "drawing_no": None, "part_name": None, "device_name": None, "quantity": None, "quantity_source": None},
        "material": {"grade_raw": None, "grade": None, "supply_code": None, "supply_raw": None, "shape": None, "system": None},
        "surface": {"raw": None, "code": None},
        "heat_treatment": {"raw": None, "code": None, "hardness": None},
        "dimensions": {"unit": "mm", "finished_sizes": [], "diameter_mm": None, "length_mm": None, "source": None},
        "features": {"holes": [], "setups_estimated": None},
        "process_main": None,
        "precision_class": None,
        "extraction": {"status": "TODO", "by": None, "at": None, "evidence": {}, "notes": []},
        "adjust": {"drawing_factor": 1.0, "override_unit_price": None, "note": None, "selected": False},
        "quality": {"status": "NEEDS_REVIEW", "review_reasons": ["未解析(extraction.status=TODO)"], "confidence_overall": None},
        "provenance": {"pipeline_version": "ingest-0.3", "processed_at": datetime.now().isoformat(timespec="seconds"),
                       "input_at": BATCH_AT or datetime.now().isoformat(timespec="seconds")},   # 入力日時 = アプリが見つけた時刻。まとめて入れた物は同じ時刻(2026-11-02)
    }


def page_tags(page) -> tuple[list[str], int]:
    w, h = page.rect.width, page.rect.height
    text = page.get_text().strip()
    imgs = page.get_images()
    tags = ["vector" if len(text) > 50 and not imgs else ("hybrid" if text and imgs else "raster")]
    long, short = max(w, h) / 72 * 25.4, min(w, h) / 72 * 25.4
    for name, (L, S) in {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594)}.items():
        if abs(long - L) < 15 and abs(short - S) < 15:
            tags.append(name)
    tags.append("landscape" if w > h else "portrait")
    return tags, len(text)


def clean_stem(name: str) -> str:
    """メール添付で付く UTF-8'ja' などを取り、フォルダ名に使えない文字を _ にする。"""
    import re
    s = re.sub(r"(?i)utf-8''?ja''?", "", name)
    s = re.sub(r'[\\/:*?"<>|]', "_", s).strip(" ._")
    return s or "noname"


def _digest_of(folder: Path, name: str):
    """そのフォルダの図面の元PDFの印(sha256)。分からなければ None"""
    for j in sorted(folder.glob("*_p*.json"))[:1]:
        try:
            d = (json.loads(j.read_text(encoding="utf-8-sig")).get("source") or {}).get("sha256")
            if d:
                return d
        except (OSError, ValueError, AttributeError):
            pass
    o = folder / "_original" / name
    return sha256(o) if o.is_file() else None


def store_find(rec_id: str):
    from . import store
    return store.find(rec_id)


SAME: list = []            # 今回の取り込みで「もう入っている」と分かって登録しなかった図面(画面に知らせる)


def _already(base: str, name: str, digest: str, work: Path) -> Optional[str]:
    """同じ名前・同じ中身の図面がもう入っているか(2026-12-24)。【2】にある物と、【3】へ移った今日の物。そのフォルダの名前か None。
    前は、続けて2回送られた2つ目が【1】に残り、1つ目が【3】へ移った後でもう一度取り込まれて、自分自身との「重複」になっていた"""
    from .paths import DONE
    from .server_id import tag
    today = datetime.now().strftime("%Y-%m-%d")
    for root in [work] + ([DONE] if work == WORK else []):
        for stem in [base, tag(base), *(f"{tag(base)}_{n}" for n in range(2, 30))]:
            d = root / stem
            if not d.is_dir():
                if stem != base and stem != tag(base):
                    break
                continue
            if _digest_of(d, name) != digest:
                continue
            if root == work:
                return stem
            for j in sorted(d.glob("*_p*.json"))[:1]:
                try:
                    at = str((json.loads(j.read_text(encoding="utf-8-sig")).get("provenance") or {}).get("input_at") or "")
                except (OSError, ValueError, AttributeError):
                    at = ""
                if at[:10] == today:
                    return stem
    return None


def _stem_for(base: str, name: str, digest: str, work: Path) -> str:
    """フォルダ・ページの名前 = 元の名前_サーバーの番号(2026-12-23 ユーザー指示: 別のサーバーのフォルダと雑にまとめても混ざらない)。
    同じ名前で中身の違う PDF がもうある時は _2・_3 … を足して別の図面にする(前は、画像だけ新しくなって解析結果が古いままだった)"""
    from .paths import ARCHIVE, DONE, TRASH
    from .server_id import tag
    roots = [work] + ([DONE, ARCHIVE, TRASH] if work == WORK else [])
    if (work / base).is_dir() and _digest_of(work / base, name) == digest:
        return base                                    # 番号を付ける前に取り込んだ物(まだ【2】にある)
    t = tag(base)
    n, stem = 2, t
    # 【3】に同じ中身の物がある時(別の日にもう一度来た図面)も番号を足す。同じ名前のままだと、前の見積の結果を上書きしてしまう(2026-12-24)
    while any((r / stem).is_dir() and _digest_of(r / stem, name) not in ((digest, None) if r in (work, roots[-1]) else (None,)) for r in roots):
        stem, n = f"{t}_{n}", n + 1
    return stem


def ingest_pdf(src: Path, work: Path = WORK, move: bool = True, dpi: int = 150, stem: Optional[str] = None,
               case: Optional[str] = None, pc: Optional[str] = None) -> list[Path]:
    """case = 【1】の中のサブフォルダ名(案件。例 案件001)。ページの名前の頭に付け、provenance.case_folder に残す。"""
    import fitz  # PyMuPDF

    from . import input_pc
    from .server_id import sid
    pc = pc or input_pc.who(src)                 # どの PC から入れたか(2026-12-25)
    digest = sha256(src)
    base, need, woke = stem or src.stem, None, []
    if move and work == WORK:                    # 同じ中身の図面が前にある → 保存も解析もしない(2026-12-25 ユーザー指示。reentry.py)
        from . import reentry
        with PDF, fitz.open(str(src)) as d0:
            n0 = len(d0)
        need, woke = reentry.take(src.name, digest, n0, case, pc, BATCH_AT)
        if not need:
            at = next((i for i in reentry._IX["d"].get((digest, 1)) or [] if (store_find(i) is not None)), None)
            input_pc.forget_wait(src)
            if not reentry.drop_source(src, digest, at and at.rsplit("_p", 1)[0]):
                _keep_original(src)
            return woke
    have = _already(base, src.name, digest, work) if move and need is None else None
    if have:
        SAME.append(src.name)
        input_pc.put(have, pc, src)              # 同じ図面を別の人も入れた → その人の「自分の図面のみ」にも出す
        print(f"同じ図面がもう入っているので、登録しませんでした: {src.name}(入っている図面 {have})。読み直す時は「再解析」を押してください")
        _keep_original(src)
        return []
    stem = _stem_for(base, src.name, digest, work)
    try:
        from . import archive
        t = archive.was_trashed(digest)
        if t:
            print(f"警告: {src.name} は以前 SKIP として削除した図面({t.get('folder')}, {t.get('at')})と同じ内容です。取り込みは続けます。")
    except Exception:  # noqa: BLE001
        pass
    dest = work / stem
    orig = dest / "_original" / src.name
    if orig.exists() and sha256(orig) == digest and not need:
        # 取り込み済み。【1】側の重複PDFは消さずに残す(削除権限が無い環境もあるため)
        return sorted(dest.glob(f"{stem}_p*.json"))
    orig.parent.mkdir(parents=True, exist_ok=True)
    if move:
        shutil.move(str(src), orig)
    else:
        shutil.copy2(src, orig)
    out, had = [], False
    with PDF:
        doc = fitz.open(orig)
        n_pages = len(doc)
    for i in need or range(1, n_pages + 1):
        pid = f"{stem}_p{i:03d}"
        with PDF:                                    # 1ページずつ順番待ち(多いページの時も、間に一覧の画像などを通す)
            page = doc[i - 1]
            one = fitz.open()
            one.insert_pdf(doc, from_page=i - 1, to_page=i - 1)
            pdf_b = one.tobytes()
            one.close()
            d = max(18, int(min(dpi, 10000 / (max(page.rect.width, page.rect.height) / 72))))      # 画像から作った PDF は紙がとても大きいことがある
            png_b = page.get_pixmap(dpi=d).tobytes("png")
            tags, nchar = page_tags(page)
            text = page.get_text() if nchar else ""
            page = None
        (dest / f"{pid}.pdf").write_bytes(pdf_b)
        (dest / f"{pid}.png").write_bytes(png_b)
        if nchar:
            (dest / f"{pid}.txt").write_text(text, encoding="utf-8")
        jp = dest / f"{pid}.json"
        if jp.exists():                              # 記録だけ残っていた図面 → 無くなっていた図面のファイルを作り直した。読んだ値はそのまま使う
            had = True
        else:
            sk = skeleton(stem, i, src.name, digest, tags, nchar)
            sk["provenance"].update(base_name=base, server_id=sid(), **({"input_pc": pc} if pc else {}))      # 番号を付ける前の名前(同じ図面が重なったかを見る)
            if case:
                sk.setdefault("provenance", {})["case_folder"] = case
                sk["category"] = case             # 一覧の「分類」(人が変えてよい。2026-10-23)
            jp.write_text(json.dumps(sk, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        out.append(jp)
    with PDF:
        doc.close()
    if had and need:
        input_pc.forget_wait(src)
        input_pc.again(stem, pc, None, BATCH_AT)
    else:
        input_pc.put(stem, pc, src)
    from . import page_index
    page_index.touch(dest)
    if move and work == WORK:
        reentry.added(digest, out, need)
    return out + woke


JUNK = {"thumbs.db", "desktop.ini", ".ds_store"}


def remove_empty_dirs(inbox: Path = INBOX) -> list[str]:
    """【1】見積もり前 の空のサブフォルダを消す(Thumbs.db・desktop.ini だけのフォルダも空とみなす)。深い方から。
    ユーザー指示 2026-10-23「空のサブフォルダは自動取り込みの前と後で削除」。【1】そのものは消さない。"""
    gone: list[str] = []
    if not inbox.exists():
        return gone
    for d in sorted((x for x in inbox.rglob("*") if x.is_dir()), key=lambda x: len(x.parts), reverse=True):
        try:
            items = list(d.iterdir())
            if all(i.is_file() and i.name.lower() in JUNK for i in items):
                for i in items:
                    i.unlink()
                d.rmdir()
                gone.append(str(d.relative_to(inbox)))
        except OSError as ex:                       # 使用中・権限なし → そのフォルダは残す
            print(f"空のフォルダを消せませんでした: {d.name} … {ex}")
    return gone


def ingest_all(inbox: Path = INBOX, work: Path = WORK, move: bool = True, skip=frozenset()) -> list[Path]:
    """skip = 今回は触らないファイル(自動の取り込みで、使用中・前に取り込めなかった物。2026-12-23)"""
    global BATCH_AT
    BATCH_AT = datetime.now().isoformat(timespec="seconds")
    SAME.clear()
    from . import reentry
    reentry.AGAIN.clear()
    try:
        made = _ingest_all(inbox, work, move, skip)
    finally:
        BATCH_AT = None
    if made:
        try:                                       # 前に解析した同じ図面があれば流用して、解析AIに回さない(2026-11-20)
            from . import reuse
            reuse.apply(made)
        except Exception as ex:  # noqa: BLE001
            print(f"同じ図面の流用でエラー(普通に解析へ回します): {type(ex).__name__}: {ex}")
    return made


DONE_SRC = Path(__file__).resolve().parents[2] / "取り込み済みの元ファイル"   # 解凍した ZIP・PDF に変えた画像の元(【6】DATA の中。消さずに残す)


def _keep_original(p: Path) -> None:
    dest = DONE_SRC / datetime.now().strftime("%Y%m")
    dest.mkdir(parents=True, exist_ok=True)
    d, i = dest / p.name, 2
    while d.exists():
        d = dest / f"{p.stem}_{i}{p.suffix}"
        i += 1
    shutil.move(str(p), str(d))


def _zip_name(info) -> str:
    """ZIP の中の名前(Windows で作った ZIP は日本語が CP932 のことがある)"""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("cp932")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return info.filename


def _pdf_problem(p: Path) -> Optional[str]:
    """取り込めない PDF の理由(開く前に【2】へ移すと、図面の無いフォルダだけが残るため、先に確かめる。2026-12-23)"""
    import fitz  # PyMuPDF
    try:
        with PDF, fitz.open(str(p)) as doc:
            return "パスワード付きの PDF です" if doc.needs_pass else None if doc.page_count else "ページがありません"
    except PermissionError:
        raise
    except Exception:  # noqa: BLE001
        with open(p, "rb"):                        # 使用中で開けない時は PermissionError にする
            pass
        return "PDF として読めません(壊れているか、書きかけです)"


def expand_inbox(inbox: Path, skip=frozenset()) -> list[str]:
    """【1】の ZIP を解凍し、画像を PDF に変える(2026-11-11 ユーザー指示)。
    ZIP: 中の PDF・画像だけを取り出し、「PDF が入っていた一番内側のフォルダ名」(フォルダが無ければ ZIP 名)のフォルダに置く → 一覧の分類になる。CAD・Excel などは無視。
    画像: PDF に変えられた物だけ(変えられない物は【1】に残す)。元の ZIP・画像は 【6】DATA/取り込み済みの元ファイル に移す"""
    import zipfile
    from . import input_pc
    msgs = []
    for z in sorted(x for x in inbox.rglob("*") if x.is_file() and x.suffix.lower() == ".zip" and x not in skip):
        try:
            n = 0
            with zipfile.ZipFile(z) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    name = _zip_name(info).replace("\\", "/")
                    parts = [x for x in name.split("/") if x and x not in (".", "..")]
                    if not parts or parts[-1].startswith(".") or "__MACOSX" in parts:
                        continue
                    ext = Path(parts[-1]).suffix.lower()
                    if ext != ".pdf" and ext not in IMAGE_EXT:
                        continue                          # CAD・Excel などは無視
                    folder = clean_stem(parts[-2]) if len(parts) > 1 else clean_stem(z.stem)
                    dest_dir = z.parent / folder
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    d, i = dest_dir / parts[-1], 2
                    while d.exists():
                        d = dest_dir / f"{Path(parts[-1]).stem}_{i}{ext}"
                        i += 1
                    tmp = d.with_name(d.name + ".part")
                    with zf.open(info) as src, open(tmp, "wb") as out:
                        shutil.copyfileobj(src, out)
                    tmp.replace(d)
                    input_pc.carry(z, d)
                    n += 1
            _keep_original(z)
            msgs.append(f"ZIP を解凍: {z.name} … {n} ファイル")
        except (zipfile.BadZipFile, OSError) as ex:
            msgs.append(f"ZIP を解凍できませんでした: {z.name} … {ex}")
    for im in sorted(x for x in inbox.rglob("*") if x.is_file() and x.suffix.lower() in IMAGE_EXT and x not in skip):
        try:
            with open(im, "rb"):                      # 使用中なら、ここで分かる
                pass
            pdf = image_to_pdf(im)
            d, i = im.with_suffix(".pdf"), 2
            while d.exists():
                d = im.with_name(f"{im.stem}_{i}.pdf")
                i += 1
            d.write_bytes(pdf)
            input_pc.carry(im, d)
            _keep_original(im)
            msgs.append(f"画像を PDF に: {im.name}")
        except Exception as ex:  # noqa: BLE001 — PDF に変えられない画像は【1】に残す
            msgs.append(f"画像を PDF にできませんでした(取り込まない): {im.name} … {ex}")
    for m in msgs:
        print(m)
    return msgs


def _ingest_all(inbox: Path, work: Path, move: bool, skip=frozenset()) -> list[Path]:
    work.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []
    try:
        expand_inbox(inbox, skip)                  # ZIP の解凍・画像の PDF 化(2026-11-11)
    except Exception as ex:  # noqa: BLE001
        print(f"ZIP・画像の取り込みで失敗: {ex}")
    remove_empty_dirs(inbox)
    # Windows/NAS は大文字小文字を区別しないので *.pdf と *.PDF で同じファイルが2回出る → 1回だけにする
    seen: set = set()
    # サブフォルダ(案件フォルダ)の中のPDFも取り込む(ユーザー 2026-10-23「フォルダ毎入れたら認識しない」)
    for p in sorted(x for x in inbox.rglob("*") if x.is_file() and x.suffix.lower() == ".pdf" and x not in skip):
        k = str(p.relative_to(inbox)).lower()
        if k in seen or not p.exists():
            continue
        seen.add(k)
        rel = p.parent.relative_to(inbox)
        case = "_".join(clean_stem(x) for x in rel.parts) if rel.parts else None
        stem = f"{case}_{clean_stem(p.stem)}" if case else (clean_stem(p.stem) if "utf-8'" in p.stem.lower() else p.stem)
        try:
            ng = _pdf_problem(p)
            if ng:
                print(f"取り込みできませんでした: {p.relative_to(inbox)} は{ng}。【1】見積もり前 に残しました。ファイルを確かめて入れ直してください")
                continue
            made += ingest_pdf(p, work, move=move, stem=stem, case=case)
        except PermissionError as ex:          # 開いている(Acrobat 等)・NASのロック → そのファイルだけ飛ばす
            print(f"取り込みできませんでした(使用中?): {p.name} … {ex}")
    remove_empty_dirs(inbox)                       # 取り込んで空になった案件フォルダも消す
    return made
