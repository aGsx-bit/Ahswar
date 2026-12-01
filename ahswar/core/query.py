from __future__ import annotations

from array import array
from bisect import bisect_right
import calendar
import datetime as _dt
import fnmatch
import os
import re
import time
from dataclasses import dataclass
from typing import Callable, Sequence

from .models import FLAG_ACTIVE, FLAG_DIR, FileIndex

FILTERS: dict[str, frozenset[str] | None] = {
    "Everything": None,
    "Audio": frozenset({"mp3", "flac", "wav", "aac", "ogg", "m4a", "wma", "opus", "alac", "aiff"}),
    "Compressed": frozenset({"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "zst", "iso", "cab"}),
    "Document": frozenset({"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "rtf", "csv", "odt", "epub"}),
    "Executable": frozenset({"exe", "msi", "bat", "cmd", "ps1", "vbs", "com", "scr", "appx", "msix"}),
    "Folder": frozenset({"__FOLDER__"}),
    "Picture": frozenset({"png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "ico", "tiff", "raw", "heic", "avif"}),
    "Video": frozenset({"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "mpg", "mpeg", "ts"}),
}

_SIZE_RE = re.compile(r"^(>=|<=|>|<|=)?\s*(\d+(?:\.\d+)?)\s*(b|kb|mb|gb|tb|k|m|g|t)?$", re.IGNORECASE)
_INT_CMP_RE = re.compile(r"^(>=|<=|>|<|=)?\s*(\d+)$")
_DM_REL_RE = re.compile(r"^(?:last)?(\d+)(min|m|h|d|w|mo|y)$", re.IGNORECASE)
_UNITS = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "m": 1024**2,
    "mb": 1024**2,
    "g": 1024**3,
    "gb": 1024**3,
    "t": 1024**4,
    "tb": 1024**4,
}
_DM_REL_SECS = {
    "min": 60,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 7 * 86400,
    "mo": 30 * 86400,
    "y": 365 * 86400,
}

@dataclass(frozen=True, slots=True)
class SearchOptions:
    query: str = ""
    filter_name: str = "Everything"
    match_case: bool = False
    match_whole_word: bool = False
    match_path: bool = False
    use_regex: bool = False
    empty_folders_only: bool = False

def tokenize_query(raw: str) -> list[str]:
    tokens: list[str] = []
    buf: list[str] = []
    in_quotes = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == '"':
            in_quotes = not in_quotes
        elif ch.isspace() and not in_quotes:
            if buf:
                tokens.append("".join(buf))
                buf.clear()
        else:
            buf.append(ch)
        i += 1
    if buf:
        tokens.append("".join(buf))
    return tokens

def _split_or_branches(token: str) -> list[str]:
    low = token.lower()
    if low.startswith("regex:") or low.startswith("!regex:") or "|" not in token:
        return [token]
    parts = [p for p in token.split("|") if p]
    return parts if parts else [token]

def _parse_size_predicate(expr: str) -> Callable[[int, bool], bool] | None:
    low = expr.strip().lower()
    if low == "empty":
        return lambda sz, is_d: (not is_d) and sz == 0
    m = _SIZE_RE.match(low)
    if not m:
        return None
    op = m.group(1) or "="
    val = float(m.group(2))
    unit = (m.group(3) or "").lower()
    target = int(val * _UNITS[unit])
    if op == ">":
        return lambda sz, is_d: (not is_d) and sz > target
    if op == ">=":
        return lambda sz, is_d: (not is_d) and sz >= target
    if op == "<":
        return lambda sz, is_d: (not is_d) and 0 <= sz < target
    if op == "<=":
        return lambda sz, is_d: (not is_d) and 0 <= sz <= target
    return lambda sz, is_d: (not is_d) and sz == target

def _parse_int_cmp(expr: str) -> Callable[[int], bool] | None:
    m = _INT_CMP_RE.match(expr.strip())
    if not m:
        return None
    op = m.group(1) or "="
    target = int(m.group(2))
    if op == ">":
        return lambda v: v > target
    if op == ">=":
        return lambda v: v >= target
    if op == "<":
        return lambda v: v < target
    if op == "<=":
        return lambda v: v <= target
    return lambda v: v == target

def _dir_depth(path_str: str) -> int:
    clean = path_str.rstrip("\\")
    if len(clean) == 2 and clean[1] == ":":
        return 0
    return clean.count("\\")

def _parent_basename(path_str: str) -> str:
    clean = path_str.rstrip("\\")
    if len(clean) == 2 and clean[1] == ":":
        return path_str
    return clean.rsplit("\\", 1)[-1]

def _range_cmp(op: str, start_ts: int, end_ts: int) -> Callable[[int], bool]:
    if op == ">":
        return lambda mt: mt >= end_ts
    if op == ">=":
        return lambda mt: mt >= start_ts
    if op == "<":
        return lambda mt: 0 < mt < start_ts
    if op == "<=":
        return lambda mt: 0 < mt < end_ts
    return lambda mt: start_ts <= mt < end_ts

def _parse_dm_predicate(expr: str) -> Callable[[int], bool] | None:
    low = expr.strip().lower()
    now = _dt.datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    if low == "today":
        ts = int(today_start.timestamp())
        return lambda mt: mt >= ts
    if low == "yesterday":
        start = int((today_start - _dt.timedelta(days=1)).timestamp())
        end = int(today_start.timestamp())
        return lambda mt: start <= mt < end
    if low == "thisweek":
        start = int((today_start - _dt.timedelta(days=today_start.weekday())).timestamp())
        return lambda mt: mt >= start
    if low == "lastweek":
        this_week = today_start - _dt.timedelta(days=today_start.weekday())
        start = int((this_week - _dt.timedelta(days=7)).timestamp())
        end = int(this_week.timestamp())
        return lambda mt: start <= mt < end
    if low == "thismonth":
        start = int(today_start.replace(day=1).timestamp())
        return lambda mt: mt >= start
    if low == "lastmonth":
        first_this = today_start.replace(day=1)
        last_prev = first_this - _dt.timedelta(days=1)
        start = int(last_prev.replace(day=1).timestamp())
        end = int(first_this.timestamp())
        return lambda mt: start <= mt < end
    if low == "thisyear":
        start = int(today_start.replace(month=1, day=1).timestamp())
        return lambda mt: mt >= start
    if low == "lastyear":
        first_this = today_start.replace(month=1, day=1)
        start = int(first_this.replace(year=first_this.year - 1).timestamp())
        end = int(first_this.timestamp())
        return lambda mt: start <= mt < end

    rel_m = _DM_REL_RE.match(low)
    if rel_m:
        amount = int(rel_m.group(1))
        unit = rel_m.group(2).lower()
        cutoff = int(now.timestamp()) - amount * _DM_REL_SECS[unit]
        return lambda mt: mt >= cutoff

    op = "="
    date_part = low
    for prefix in (">=", "<=", ">", "<", "="):
        if low.startswith(prefix):
            op = prefix
            date_part = low[len(prefix) :]
            break

    try:
        parsed = _dt.datetime.strptime(date_part, "%Y-%m-%d")
        return _range_cmp(op, int(parsed.timestamp()), int((parsed + _dt.timedelta(days=1)).timestamp()))
    except ValueError:
        pass

    try:
        parsed_m = _dt.datetime.strptime(date_part, "%Y-%m")
        days_in_month = calendar.monthrange(parsed_m.year, parsed_m.month)[1]
        end_m = parsed_m + _dt.timedelta(days=days_in_month)
        return _range_cmp(op, int(parsed_m.timestamp()), int(end_m.timestamp()))
    except ValueError:
        return None

def validate_search_query(options: SearchOptions) -> str | None:
    raw_query = options.query.strip()
    if not raw_query:
        return None
    rx_flags = 0 if options.match_case else re.IGNORECASE
    if options.use_regex:
        try:
            re.compile(raw_query, rx_flags)
        except re.error as exc:
            return str(exc)
        return None
    for tok in tokenize_query(raw_query):
        for branch in _split_or_branches(tok):
            atom = branch[1:] if branch.startswith("!") and len(branch) > 1 else branch
            low = atom.lower()
            if low.startswith("regex:") and len(atom) > 6:
                try:
                    re.compile(atom[6:], rx_flags)
                except re.error as exc:
                    return str(exc)
    return None

def _find_blob_candidates(
    index: FileIndex,
    needle_b: bytes,
    should_abort: Callable[[], bool] | None = None,
) -> array | None:
    out = array("I")
    if not needle_b:
        return out
    pos = 1
    lo = 0
    hits = 0
    with index.lock:
        arena_ver = index.arena_version
        start_n = index.count
        if start_n == 0:
            return out
        blob = index.name_lower_blob
        offs = index.name_lower_offs
        flags = index.flags
        blob_limit = offs[start_n]

    while pos < blob_limit:
        if should_abort and should_abort():
            return None
        chunk_hits = 0
        with index.lock:
            if index.arena_version != arena_ver:
                return None
            while pos < blob_limit and chunk_hits < 8192:
                hit = blob.find(needle_b, pos, blob_limit)
                if hit == -1:
                    return out
                if hit < offs[lo + 1]:
                    idx = lo
                else:
                    idx = bisect_right(offs, hit, lo, start_n + 1) - 1
                lo = idx + 1
                if flags[idx] & FLAG_ACTIVE:
                    out.append(idx)
                pos = offs[lo]
                chunk_hits += 1
                hits += 1
                if should_abort and (hits & 2047) == 0 and should_abort():
                    return None
        time.sleep(0)
    return out

def execute_search(
    index: FileIndex,
    options: SearchOptions,
    should_abort: Callable[[], bool] | None = None,
    candidate_subset: Sequence[int] | None = None,
) -> Sequence[int] | None:
    filter_exts = FILTERS.get(options.filter_name)
    only_folders_filter = filter_exts is not None and "__FOLDER__" in filter_exts
    raw_query = options.query.strip()

    with index.lock:
        arena_ver = index.arena_version
        n = index.count
        tombstones = index.tombstones
        flags = index.flags
        dirs = index.dirs
        dir_ids = index.dir_ids
        ext_table = index.ext_table
        ext_ids = index.ext_ids
        sizes = index.sizes
        mtimes = index.mtimes
        name_blob = index.name_blob
        name_offs = index.name_offs
        name_lower_blob = index.name_lower_blob
        name_lower_offs = index.name_lower_offs

        allowed_ext_ids: set[int] | None = None
        if filter_exts is not None and not only_folders_filter:
            allowed_ext_ids = {i for i, e in enumerate(ext_table) if e in filter_exts}

        if not raw_query and filter_exts is None:
            if options.empty_folders_only:
                return index.get_folder_ids()
            if tombstones == 0:
                return range(n)
            return array("I", (i for i in range(n) if flags[i] & FLAG_ACTIVE))

        if not raw_query and only_folders_filter:
            return index.get_folder_ids()

    if not raw_query and filter_exts is not None:
        out = array("I")
        for base in range(0, n, 16384):
            if should_abort and should_abort():
                return None
            end = min(n, base + 16384)
            with index.lock:
                if index.arena_version != arena_ver:
                    return None
                for idx in range(base, end):
                    if (flags[idx] & FLAG_ACTIVE) and not (flags[idx] & FLAG_DIR) and ext_ids[idx] in allowed_ext_ids:
                        out.append(idx)
            time.sleep(0)
        return out

    if options.use_regex:
        rx_flags = 0 if options.match_case else re.IGNORECASE
        try:
            rx = re.compile(raw_query, rx_flags)
        except re.error:
            return array("I")
        out = array("I")
        for base in range(0, n, 8192):
            if should_abort and should_abort():
                return None
            end = min(n, base + 8192)
            with index.lock:
                if index.arena_version != arena_ver:
                    return None
                for idx in range(base, end):
                    if not (flags[idx] & FLAG_ACTIVE):
                        continue
                    if filter_exts is not None:
                        is_d = bool(flags[idx] & FLAG_DIR)
                        if only_folders_filter:
                            if not is_d:
                                continue
                        elif is_d or ext_ids[idx] not in allowed_ext_ids:
                            continue
                    target = index.full_path(idx) if options.match_path else index.get_name(idx)
                    if rx.search(target):
                        out.append(idx)
            time.sleep(0)
        return out

    is_plain_single = (
        not options.match_whole_word
        and not options.match_case
        and not options.match_path
        and filter_exts is None
        and " " not in raw_query
        and not any(c in raw_query for c in ('"', "!", "|", "*", "?", ":"))
    )

    if is_plain_single:
        needle_b = raw_query.lower().encode("utf-8", errors="replace")
        if candidate_subset is not None:
            out = array("I")
            total_sub = len(candidate_subset)
            for base in range(0, total_sub, 8192):
                if should_abort and should_abort():
                    return None
                chunk = candidate_subset[base : base + 8192]
                with index.lock:
                    if index.arena_version != arena_ver:
                        return None
                    for idx in chunk:
                        if idx < n and (flags[idx] & FLAG_ACTIVE) and needle_b in name_lower_blob[name_lower_offs[idx] : name_lower_offs[idx + 1] - 1]:
                            out.append(idx)
                time.sleep(0)
            return out
        return _find_blob_candidates(index, needle_b, should_abort=should_abort)

    tokens = tokenize_query(raw_query)

    candidate_indices: Sequence[int] | None = candidate_subset
    if candidate_indices is None and not options.match_path and not options.match_case and not options.match_whole_word:
        best_tok = ""
        for tok in tokens:
            if (
                "|" not in tok
                and not tok.startswith("!")
                and "*" not in tok
                and "?" not in tok
                and ":" not in tok
                and len(tok) > len(best_tok)
            ):
                best_tok = tok
        if best_tok:
            candidate_indices = _find_blob_candidates(
                index,
                best_tok.lower().encode("utf-8", errors="replace"),
                should_abort=should_abort,
            )
            if candidate_indices is None:
                return None

    def item_name(idx: int) -> str:
        return bytes(name_blob[name_offs[idx]:name_offs[idx + 1] - 1]).decode("utf-8", errors="replace")

    def item_path(idx: int) -> str:
        parent = dirs[dir_ids[idx]]
        name = item_name(idx)
        return parent + name if parent.endswith("\\") else f"{parent}\\{name}"

    cur_meta_sz = -1
    cur_meta_mt = 0
    cur_meta_ok = True

    def compile_atom(atom: str) -> Callable[[int], bool]:
        negated = False
        if atom.startswith("!") and len(atom) > 1:
            negated = True
            atom = atom[1:]
        pred, is_meta = _compile_positive_atom(atom, options)
        if not negated:
            return pred
        if is_meta:
            def neg_meta(idx: int) -> bool:
                if not cur_meta_ok or cur_meta_sz == -2:
                    return False
                return not pred(idx)
            return neg_meta
        return lambda idx: not pred(idx)

    def _compile_positive_atom(atom: str, opts: SearchOptions) -> tuple[Callable[[int], bool], bool]:
        low = atom.lower()

        if low in ("file:", "files:"):
            return (lambda idx: not bool(flags[idx] & FLAG_DIR)), False
        if low in ("folder:", "folders:", "dir:", "dirs:"):
            return (lambda idx: bool(flags[idx] & FLAG_DIR)), False

        if low.startswith("ext:") and len(atom) > 4:
            ext_set = frozenset(
                p.strip().lstrip(".").lower()
                for p in re.split(r"[;,]", low[4:])
                if p.strip()
            )
            matching_eids = frozenset(i for i, e in enumerate(ext_table) if e in ext_set)
            return (lambda idx: (not (flags[idx] & FLAG_DIR)) and ext_ids[idx] in matching_eids), False

        if low.startswith("size:") and len(atom) > 5:
            sz_pred = _parse_size_predicate(atom[5:])
            if sz_pred is not None:
                return (lambda idx: cur_meta_ok and cur_meta_sz != -2 and sz_pred(cur_meta_sz, bool(flags[idx] & FLAG_DIR))), True

        if low.startswith("dm:") and len(atom) > 3:
            dm_pred = _parse_dm_predicate(atom[3:])
            if dm_pred is not None:
                return (lambda idx: cur_meta_ok and cur_meta_sz != -2 and dm_pred(cur_meta_mt)), True

        if low.startswith("depth:") and len(atom) > 6:
            depth_pred = _parse_int_cmp(atom[6:])
            if depth_pred is not None:
                matched_dids = {did for did, d in enumerate(dirs) if depth_pred(_dir_depth(d))}
                return (lambda idx: dir_ids[idx] in matched_dids), False

        if low.startswith("len:") and len(atom) > 4:
            len_pred = _parse_int_cmp(atom[4:])
            if len_pred is not None:
                return (lambda idx: len_pred(len(item_name(idx)))), False

        if low.startswith("parent:") and len(atom) > 7:
            pat = atom[7:]
            rx_flags = 0 if opts.match_case else re.IGNORECASE
            if "*" in pat or "?" in pat:
                p_rx = re.compile(fnmatch.translate(pat), rx_flags)
                matched_dids = {did for did, d in enumerate(dirs) if p_rx.match(_parent_basename(d))}
            elif opts.match_case:
                matched_dids = {did for did, d in enumerate(dirs) if pat in _parent_basename(d)}
            else:
                pat_low = pat.lower()
                matched_dids = {did for did, d in enumerate(dirs) if pat_low in _parent_basename(d).lower()}
            return (lambda idx: dir_ids[idx] in matched_dids), False

        force_path = False
        text = atom
        if low.startswith("path:") and len(atom) > 5:
            force_path = True
            text = atom[5:]

        if low.startswith("regex:") and len(atom) > 6:
            pattern = atom[6:]
            rx_flags = 0 if opts.match_case else re.IGNORECASE
            try:
                rx = re.compile(pattern, rx_flags)
            except re.error:
                return (lambda idx: False), False
            if force_path or opts.match_path:
                return (lambda idx: bool(rx.search(item_path(idx)))), False
            return (lambda idx: bool(rx.search(item_name(idx)))), False

        if "*" in text or "?" in text:
            rx_text = fnmatch.translate(text)
            rx_flags = 0 if opts.match_case else re.IGNORECASE
            rx = re.compile(rx_text, rx_flags)
            if force_path or opts.match_path:
                return (lambda idx: bool(rx.match(item_path(idx)))), False
            return (lambda idx: bool(rx.match(item_name(idx)))), False

        if opts.match_whole_word:
            rx_flags = 0 if opts.match_case else re.IGNORECASE
            rx = re.compile(rf"\b{re.escape(text)}\b", rx_flags)
            if force_path or opts.match_path:
                return (lambda idx: bool(rx.search(item_path(idx)))), False
            return (lambda idx: bool(rx.search(item_name(idx)))), False

        if opts.match_case:
            needle_b = text.encode("utf-8", errors="replace")
            if force_path or opts.match_path:
                matched_dids = {did for did, d in enumerate(dirs) if text in d}
                return (lambda idx: (
                    dir_ids[idx] in matched_dids
                    or needle_b in name_blob[name_offs[idx] : name_offs[idx + 1] - 1]
                )), False
            return (lambda idx: needle_b in name_blob[name_offs[idx] : name_offs[idx + 1] - 1]), False

        needle_low = text.lower()
        needle_low_b = needle_low.encode("utf-8", errors="replace")
        if force_path or opts.match_path:
            matched_dids = {did for did, d in enumerate(dirs) if needle_low in d.lower()}
            return (lambda idx: (
                dir_ids[idx] in matched_dids
                or needle_low_b in name_lower_blob[name_lower_offs[idx] : name_lower_offs[idx + 1] - 1]
            )), False
        return (lambda idx: needle_low_b in name_lower_blob[name_lower_offs[idx] : name_lower_offs[idx + 1] - 1]), False

    def uses_metadata(token: str) -> bool:
        return any(branch.lstrip("!").lower().startswith(("size:", "dm:"))
                   for branch in _split_or_branches(token))

    def branch_kind(token: str) -> tuple[bool, bool]:
        need_sz = False
        need_dm = False
        for branch in _split_or_branches(token):
            low_b = branch.lstrip("!").lower()
            if low_b.startswith("size:"):
                need_sz = True
            elif low_b.startswith("dm:"):
                need_dm = True
        return need_sz, need_dm

    fast_predicates: list[Callable[[int], bool]] = []
    meta_predicates: list[Callable[[int], bool]] = []
    need_size_meta = False
    need_dm_meta = False

    for tok in tokens:
        branches = _split_or_branches(tok)
        has_meta = uses_metadata(tok)
        if has_meta:
            sz_b, dm_b = branch_kind(tok)
            need_size_meta = need_size_meta or sz_b
            need_dm_meta = need_dm_meta or dm_b
            target_list = meta_predicates
        else:
            target_list = fast_predicates

        if len(branches) == 1:
            target_list.append(compile_atom(branches[0]))
        else:
            compiled_branches = [compile_atom(b) for b in branches]
            target_list.append(lambda idx, br=compiled_branches: any(fn(idx) for fn in br))

    needs_metadata = bool(meta_predicates)
    iter_source = candidate_indices if candidate_indices is not None else range(n)
    total_len = len(iter_source)
    out = array("I")

    for base in range(0, total_len, 16384):
        if should_abort and should_abort():
            return None
        chunk = iter_source[base : base + 16384]

        if not needs_metadata:
            with index.lock:
                if index.arena_version != arena_ver:
                    return None
                for idx in chunk:
                    if idx >= n or not (flags[idx] & FLAG_ACTIVE):
                        continue
                    if filter_exts is not None:
                        is_d = bool(flags[idx] & FLAG_DIR)
                        if only_folders_filter:
                            if not is_d:
                                continue
                        elif is_d or ext_ids[idx] not in allowed_ext_ids:
                            continue
                    matched = True
                    for pred in fast_predicates:
                        if not pred(idx):
                            matched = False
                            break
                    if matched:
                        out.append(idx)
            time.sleep(0)
            continue

        chunk_slots: list[tuple[int, int]] = []
        pending_stat: list[tuple[int, int, str, bool]] = []

        with index.lock:
            if index.arena_version != arena_ver:
                return None
            for idx in chunk:
                if idx >= n or not (flags[idx] & FLAG_ACTIVE):
                    continue
                if filter_exts is not None:
                    is_d = bool(flags[idx] & FLAG_DIR)
                    if only_folders_filter:
                        if not is_d:
                            continue
                    elif is_d or ext_ids[idx] not in allowed_ext_ids:
                        continue
                matched = True
                for pred in fast_predicates:
                    if not pred(idx):
                        matched = False
                        break
                if not matched:
                    continue

                is_d = bool(flags[idx] & FLAG_DIR)
                sz = -1 if is_d else sizes[idx]
                mt = mtimes[idx]
                missing = (need_size_meta and not is_d and sz == -1) or (need_dm_meta and mt == 0)
                if missing and sz != -2:
                    slot = len(chunk_slots)
                    chunk_slots.append((idx, -1))
                    pending_stat.append((slot, idx, item_path(idx), is_d))
                else:
                    cur_meta_sz = sz
                    cur_meta_mt = mt
                    cur_meta_ok = (sz != -2)
                    ok_meta = True
                    for pred in meta_predicates:
                        if not pred(idx):
                            ok_meta = False
                            break
                    if ok_meta:
                        chunk_slots.append((idx, 1))

        if pending_stat:
            hydrated_updates: list[tuple[int, bool, int, int]] = []
            for pos, (slot, idx, full_path, is_d) in enumerate(pending_stat):
                if (pos & 31) == 0 and should_abort and should_abort():
                    return None
                try:
                    st = os.stat(full_path, follow_symlinks=False)
                    sz = -1 if is_d else st.st_size
                    mt_i = int(st.st_mtime)
                    mt = 0 if mt_i < 0 else min(0xFFFFFFFF, mt_i)
                    stat_ok = True
                except OSError:
                    sz = -2
                    mt = 1
                    stat_ok = False
                hydrated_updates.append((idx, is_d, sz, mt))

                cur_meta_sz = sz
                cur_meta_mt = mt
                cur_meta_ok = stat_ok
                ok_meta = True
                for pred in meta_predicates:
                    if not pred(idx):
                        ok_meta = False
                        break
                if ok_meta:
                    chunk_slots[slot] = (idx, 1)

            with index.lock:
                if index.arena_version == arena_ver:
                    for uidx, is_d, sz, mt in hydrated_updates:
                        if uidx < index.count:
                            index.sizes[uidx] = -1 if is_d else sz
                            index.mtimes[uidx] = mt

        for idx, hit in chunk_slots:
            if hit == 1:
                out.append(idx)
        time.sleep(0)

    return out
