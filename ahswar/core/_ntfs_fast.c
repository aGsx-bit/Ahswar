#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <winioctl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT
#endif

#ifndef FSCTL_ENUM_USN_DATA
#define FSCTL_ENUM_USN_DATA 0x000900B3
#endif

#define IO_BUF_BYTES (512u * 1024u)
#define MAX_EXT_COUNT 65534u
#define EXT_HASH_CAP  131072u

typedef struct {
    HANDLE   vol_handle;
    uint64_t next_usn;
    uint64_t start_frn;
    uint8_t* io_buf;
    int      eof;
    DWORD    last_err;
    uint32_t empty_calls;

    uint64_t* dir_frns;
    uint64_t* dir_pfrns;
    uint16_t* dir_names;
    uint32_t* dir_offs;
    uint32_t  dir_count;
    uint32_t  dir_cap;
    uint32_t  dir_wpos;
    uint32_t  dir_wcap;

    uint64_t* file_pfrns;
    uint8_t*  file_names;
    uint32_t* file_offs;
    uint32_t  file_count;
    uint32_t  file_cap;
    uint32_t  file_bpos;
    uint32_t  file_bcap;
} NtfsScanCtx;

typedef struct {
    uint8_t*  name_blob;
    uint32_t  name_blob_len;
    uint32_t* name_offs;

    uint8_t*  name_lower_blob;
    uint32_t  name_lower_blob_len;
    uint32_t* name_lower_offs;

    uint32_t* dir_ids;
    uint16_t* ext_ids;
    uint32_t  out_count;

    char*     new_exts_nul;
    uint32_t  new_exts_bytes;
    uint32_t  new_ext_count;
} NtfsPackResult;

typedef struct {
    uint64_t frn;
    uint32_t did;
} FrnDidPair;

static int grow_buf(void** ptr, size_t elem_size, uint32_t* cap, uint32_t need) {
    if (need <= *cap) return 1;
    uint32_t next = *cap ? *cap : 4096u;
    while (next < need) {
        if (next > UINT32_MAX / 2u) {
            next = need;
            break;
        }
        next *= 2u;
    }
    void* p = realloc(*ptr, (size_t)next * elem_size);
    if (!p) return 0;
    *ptr = p;
    *cap = next;
    return 1;
}

static uint32_t utf16_to_utf8_and_lower(
    const uint16_t* wname,
    uint32_t wlen,
    uint8_t* out_orig,
    uint32_t orig_cap,
    uint8_t* out_low,
    uint32_t low_cap,
    uint32_t* out_orig_len,
    uint32_t* out_low_len,
    int32_t* out_dot_pos
) {
    int ascii = 1;
    int32_t dot = -1;
    for (uint32_t i = 0; i < wlen; i++) {
        uint16_t w = wname[i];
        if (w >= 0x80u) {
            ascii = 0;
            break;
        }
        if (w == (uint16_t)'.') dot = (int32_t)i;
    }
    if (ascii && wlen <= orig_cap && wlen <= low_cap) {
        for (uint32_t i = 0; i < wlen; i++) {
            uint8_t c = (uint8_t)wname[i];
            out_orig[i] = c;
            out_low[i] = (c >= 'A' && c <= 'Z') ? (uint8_t)(c + 32) : c;
        }
        *out_orig_len = wlen;
        *out_low_len = wlen;
        *out_dot_pos = dot;
        return 1;
    }

    int olen = 0;
    int llen = 0;
    if (wlen > 0) {
        olen = WideCharToMultiByte(CP_UTF8, 0, (LPCWCH)wname, (int)wlen, (LPSTR)out_orig, (int)orig_cap, NULL, NULL);
        if (olen <= 0) return 0;

        uint16_t stack_buf[512];
        uint16_t* wtmp = wlen <= 512u ? stack_buf : (uint16_t*)malloc((size_t)wlen * sizeof(uint16_t));
        if (!wtmp) return 0;
        memcpy(wtmp, wname, (size_t)wlen * sizeof(uint16_t));
        CharLowerBuffW((LPWSTR)wtmp, (DWORD)wlen);
        llen = WideCharToMultiByte(CP_UTF8, 0, (LPCWCH)wtmp, (int)wlen, (LPSTR)out_low, (int)low_cap, NULL, NULL);
        if (wtmp != stack_buf) free(wtmp);
        if (llen <= 0) return 0;
    }

    dot = -1;
    for (int i = llen - 1; i > 0; i--) {
        if (out_low[i] == (uint8_t)'.') {
            dot = i;
            break;
        }
    }
    *out_orig_len = (uint32_t)olen;
    *out_low_len = (uint32_t)llen;
    *out_dot_pos = dot;
    return 1;
}

EXPORT NtfsScanCtx* ntfs_scan_open(const wchar_t* vol_path, int64_t max_usn) {
    HANDLE h = CreateFileW(
        vol_path,
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        NULL,
        OPEN_EXISTING,
        0,
        NULL
    );
    if (h == INVALID_HANDLE_VALUE) return NULL;

    NtfsScanCtx* ctx = (NtfsScanCtx*)calloc(1, sizeof(NtfsScanCtx));
    if (!ctx) {
        CloseHandle(h);
        return NULL;
    }
    ctx->vol_handle = h;
    ctx->next_usn = (uint64_t)max_usn;
    ctx->io_buf = (uint8_t*)malloc(IO_BUF_BYTES);
    ctx->dir_cap = 32768u;
    ctx->dir_wcap = 1024u * 1024u;
    ctx->file_cap = 131072u;
    ctx->file_bcap = 8u * 1024u * 1024u;

    ctx->dir_frns = (uint64_t*)malloc((size_t)ctx->dir_cap * sizeof(uint64_t));
    ctx->dir_pfrns = (uint64_t*)malloc((size_t)ctx->dir_cap * sizeof(uint64_t));
    ctx->dir_offs = (uint32_t*)malloc((size_t)(ctx->dir_cap + 1u) * sizeof(uint32_t));
    ctx->dir_names = (uint16_t*)malloc((size_t)ctx->dir_wcap * sizeof(uint16_t));

    ctx->file_pfrns = (uint64_t*)malloc((size_t)ctx->file_cap * sizeof(uint64_t));
    ctx->file_offs = (uint32_t*)malloc((size_t)(ctx->file_cap + 1u) * sizeof(uint32_t));
    ctx->file_names = (uint8_t*)malloc((size_t)ctx->file_bcap);

    if (!ctx->io_buf || !ctx->dir_frns || !ctx->dir_pfrns || !ctx->dir_offs || !ctx->dir_names ||
        !ctx->file_pfrns || !ctx->file_offs || !ctx->file_names) {
        CloseHandle(h);
        free(ctx->io_buf);
        free(ctx->dir_frns);
        free(ctx->dir_pfrns);
        free(ctx->dir_offs);
        free(ctx->dir_names);
        free(ctx->file_pfrns);
        free(ctx->file_offs);
        free(ctx->file_names);
        free(ctx);
        return NULL;
    }
    ctx->dir_offs[0] = 0;
    ctx->file_offs[0] = 0;
    return ctx;
}

EXPORT void ntfs_scan_close(NtfsScanCtx* ctx) {
    if (!ctx) return;
    if (ctx->vol_handle && ctx->vol_handle != INVALID_HANDLE_VALUE) {
        CloseHandle(ctx->vol_handle);
    }
    free(ctx->io_buf);
    free(ctx->dir_frns);
    free(ctx->dir_pfrns);
    free(ctx->dir_offs);
    free(ctx->dir_names);
    free(ctx->file_pfrns);
    free(ctx->file_offs);
    free(ctx->file_names);
    free(ctx);
}

EXPORT int ntfs_scan_step(NtfsScanCtx* ctx, uint32_t max_items_batch, volatile int32_t* cancel_flag) {
    if (!ctx || ctx->eof) return 1;
    uint32_t batch_items = 0;

    while (batch_items < max_items_batch) {
        if (cancel_flag && *cancel_flag) return -2;

        struct {
            uint64_t start_frn;
            uint64_t low_usn;
            uint64_t high_usn;
        } in_buf = {ctx->start_frn, 0u, ctx->next_usn};

        DWORD bytes_ret = 0;
        BOOL ok = DeviceIoControl(
            ctx->vol_handle,
            FSCTL_ENUM_USN_DATA,
            &in_buf,
            (DWORD)sizeof(in_buf),
            ctx->io_buf,
            IO_BUF_BYTES,
            &bytes_ret,
            NULL
        );
        if (!ok) {
            DWORD err = GetLastError();
            if (err == ERROR_HANDLE_EOF) {
                ctx->eof = 1;
                return 1;
            }
            ctx->last_err = err;
            return -1;
        }
        if (bytes_ret <= 8u) {
            ctx->eof = 1;
            return 1;
        }

        uint64_t next_frn = 0;
        memcpy(&next_frn, ctx->io_buf, sizeof(uint64_t));
        if (next_frn == ctx->start_frn) {
            ctx->eof = 1;
            return 1;
        }
        ctx->start_frn = next_frn;
        uint32_t items_before = batch_items;
        DWORD off = 8u;
        while (off + 60u <= bytes_ret) {
            const uint8_t* rec = ctx->io_buf + off;
            uint32_t rec_len;
            uint16_t major_ver;
            memcpy(&rec_len, rec, 4);
            memcpy(&major_ver, rec + 4, 2);
            if (rec_len < 60u || off + rec_len > bytes_ret) break;

            if (major_ver == 2u) {
                uint64_t frn, pfrn;
                uint32_t attrs;
                uint16_t fn_len, fn_off;
                memcpy(&frn, rec + 8, 8);
                memcpy(&pfrn, rec + 16, 8);
                memcpy(&attrs, rec + 52, 4);
                memcpy(&fn_len, rec + 56, 2);
                memcpy(&fn_off, rec + 58, 2);

                if (fn_off >= 60u && (uint32_t)fn_off + fn_len <= rec_len && (fn_len & 1u) == 0u) {
                    uint64_t frn48 = frn & 0x0000FFFFFFFFFFFFULL;
                    uint64_t pfrn48 = pfrn & 0x0000FFFFFFFFFFFFULL;
                    const uint8_t* name_ptr = rec + fn_off;

                    if (attrs & FILE_ATTRIBUTE_DIRECTORY) {
                        uint32_t wlen = fn_len / 2u;
                        if (ctx->dir_count + 1u >= ctx->dir_cap) {
                            uint32_t target_cap = ctx->dir_cap ? ctx->dir_cap * 2u : 32768u;
                            uint32_t c1 = ctx->dir_cap, c2 = ctx->dir_cap, c3 = ctx->dir_cap + 1u;
                            if (!grow_buf((void**)&ctx->dir_frns, sizeof(uint64_t), &c1, target_cap) ||
                                !grow_buf((void**)&ctx->dir_pfrns, sizeof(uint64_t), &c2, target_cap) ||
                                !grow_buf((void**)&ctx->dir_offs, sizeof(uint32_t), &c3, target_cap + 1u)) {
                                return -1;
                            }
                            ctx->dir_cap = c1;
                        }
                        if (ctx->dir_wpos + wlen > ctx->dir_wcap) {
                            if (!grow_buf((void**)&ctx->dir_names, sizeof(uint16_t), &ctx->dir_wcap, ctx->dir_wpos + wlen)) return -1;
                        }
                        uint32_t di = ctx->dir_count;
                        ctx->dir_frns[di] = frn48;
                        ctx->dir_pfrns[di] = pfrn48;
                        if (wlen) memcpy(ctx->dir_names + ctx->dir_wpos, name_ptr, fn_len);
                        ctx->dir_wpos += wlen;
                        ctx->dir_offs[di + 1u] = ctx->dir_wpos;
                        ctx->dir_count = di + 1u;
                    } else {
                        if (ctx->file_count + 1u >= ctx->file_cap) {
                            uint32_t target_cap = ctx->file_cap ? ctx->file_cap * 2u : 131072u;
                            uint32_t c1 = ctx->file_cap, c2 = ctx->file_cap + 1u;
                            if (!grow_buf((void**)&ctx->file_pfrns, sizeof(uint64_t), &c1, target_cap) ||
                                !grow_buf((void**)&ctx->file_offs, sizeof(uint32_t), &c2, target_cap + 1u)) {
                                return -1;
                            }
                            ctx->file_cap = c1;
                        }
                        if ((uint64_t)ctx->file_bpos + fn_len > (uint64_t)UINT32_MAX - 16u) return -1;
                        if (ctx->file_bpos + fn_len > ctx->file_bcap) {
                            if (!grow_buf((void**)&ctx->file_names, 1, &ctx->file_bcap, ctx->file_bpos + fn_len)) return -1;
                        }
                        uint32_t fi = ctx->file_count;
                        ctx->file_pfrns[fi] = pfrn48;
                        if (fn_len) memcpy(ctx->file_names + ctx->file_bpos, name_ptr, fn_len);
                        ctx->file_bpos += fn_len;
                        ctx->file_offs[fi + 1u] = ctx->file_bpos;
                        ctx->file_count = fi + 1u;
                    }
                    batch_items++;
                }
            }
            off += rec_len;
        }
        if (batch_items == items_before) {
            ctx->empty_calls++;
            if (ctx->empty_calls >= 4096u) {
                ctx->eof = 1;
                return 1;
            }
        } else {
            ctx->empty_calls = 0;
        }
    }
    return 0;
}

EXPORT uint32_t ntfs_scan_counts(const NtfsScanCtx* ctx, uint32_t* out_files, uint32_t* out_dirs) {
    if (!ctx) return 0;
    if (out_files) *out_files = ctx->file_count;
    if (out_dirs) *out_dirs = ctx->dir_count;
    return ctx->file_count + ctx->dir_count;
}

EXPORT uint32_t ntfs_scan_export_dirs(
    const NtfsScanCtx* ctx,
    uint64_t** out_frns,
    uint64_t** out_pfrns,
    char** out_utf8_nul,
    uint32_t* out_utf8_len
) {
    if (!ctx || !ctx->dir_count) {
        if (out_utf8_len) *out_utf8_len = 0;
        return 0;
    }
    uint32_t cap = ctx->dir_wpos * 3u + ctx->dir_count + 16u;
    char* buf = (char*)malloc(cap);
    if (!buf) return 0;

    uint32_t pos = 0;
    for (uint32_t i = 0; i < ctx->dir_count; i++) {
        uint32_t s = ctx->dir_offs[i];
        uint32_t wlen = ctx->dir_offs[i + 1u] - s;
        if (pos + wlen * 4u + 4u > cap) {
            uint32_t next_cap = cap * 2u + wlen * 4u + 16u;
            char* nb = (char*)realloc(buf, next_cap);
            if (!nb) {
                free(buf);
                return 0;
            }
            buf = nb;
            cap = next_cap;
        }
        int ascii = 1;
        const uint16_t* wp = ctx->dir_names + s;
        for (uint32_t k = 0; k < wlen; k++) {
            if (wp[k] >= 0x80u) {
                ascii = 0;
                break;
            }
        }
        if (ascii) {
            for (uint32_t k = 0; k < wlen; k++) {
                buf[pos++] = (char)wp[k];
            }
        } else {
            int n = WideCharToMultiByte(CP_UTF8, 0, (LPCWCH)wp, (int)wlen, buf + pos, (int)(cap - pos - 1u), NULL, NULL);
            if (n > 0) pos += (uint32_t)n;
        }
        buf[pos++] = '\0';
    }
    *out_frns = ctx->dir_frns;
    *out_pfrns = ctx->dir_pfrns;
    *out_utf8_nul = buf;
    *out_utf8_len = pos;
    return ctx->dir_count;
}

EXPORT void ntfs_free_mem(void* ptr) {
    free(ptr);
}

static int cmp_frn_pair(const void* a, const void* b) {
    const FrnDidPair* pa = (const FrnDidPair*)a;
    const FrnDidPair* pb = (const FrnDidPair*)b;
    if (pa->frn < pb->frn) return -1;
    if (pa->frn > pb->frn) return 1;
    return 0;
}

static inline uint32_t lookup_frn(const FrnDidPair* pairs, uint32_t count, uint64_t frn) {
    uint32_t lo = 0, hi = count;
    while (lo < hi) {
        uint32_t mid = lo + (hi - lo) / 2u;
        uint64_t mf = pairs[mid].frn;
        if (mf < frn) lo = mid + 1u;
        else if (mf > frn) hi = mid;
        else return pairs[mid].did;
    }
    return UINT32_MAX;
}

static inline uint64_t fnv1a_bytes(const uint8_t* p, uint32_t len) {
    uint64_t h = 14695981039346656037ULL;
    for (uint32_t i = 0; i < len; i++) {
        h ^= p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

typedef struct {
    uint32_t str_off;
    uint16_t str_len;
    uint16_t ext_id;
} ExtSlot;

EXPORT NtfsPackResult* ntfs_pack_raw_files(
    const uint64_t* file_pfrns,
    const uint8_t*  file_names,
    const uint32_t* file_offs,
    uint32_t        file_count,
    const uint64_t* valid_frns,
    const uint32_t* valid_dids,
    uint32_t        valid_count,
    const char*     init_exts_nul,
    uint32_t        init_ext_count,
    uint32_t        base_name_len,
    uint32_t        base_lower_len
) {
    if (!file_count || !valid_count) {
        return (NtfsPackResult*)calloc(1, sizeof(NtfsPackResult));
    }

    FrnDidPair* pairs = (FrnDidPair*)malloc((size_t)valid_count * sizeof(FrnDidPair));
    if (!pairs) return NULL;
    for (uint32_t i = 0; i < valid_count; i++) {
        pairs[i].frn = valid_frns[i];
        pairs[i].did = valid_dids[i];
    }
    qsort(pairs, valid_count, sizeof(FrnDidPair), cmp_frn_pair);

    ExtSlot* htab = (ExtSlot*)calloc(EXT_HASH_CAP, sizeof(ExtSlot));
    uint32_t ext_buf_cap = 262144u;
    uint32_t ext_buf_pos = 0;
    char* ext_buf = (char*)malloc(ext_buf_cap);
    if (!htab || !ext_buf) {
        free(pairs);
        free(htab);
        free(ext_buf);
        return NULL;
    }

    uint32_t cur_ext_count = 0;
    const char* ep = init_exts_nul;
    for (uint32_t ei = 0; ei < init_ext_count && ei < MAX_EXT_COUNT; ei++) {
        uint32_t elen = (uint32_t)strlen(ep);
        if (elen > 0) {
            if (ext_buf_pos + elen + 1u > ext_buf_cap) {
                uint32_t nc = ext_buf_cap * 2u + elen + 1u;
                char* nb = (char*)realloc(ext_buf, nc);
                if (!nb) { free(pairs); free(htab); free(ext_buf); return NULL; }
                ext_buf = nb;
                ext_buf_cap = nc;
            }
            uint32_t soff = ext_buf_pos;
            memcpy(ext_buf + soff, ep, elen + 1u);
            ext_buf_pos += elen + 1u;
            uint32_t mask = EXT_HASH_CAP - 1u;
            uint32_t slot = (uint32_t)fnv1a_bytes((const uint8_t*)(ext_buf + soff), elen) & mask;
            while (htab[slot].str_len != 0) slot = (slot + 1u) & mask;
            htab[slot].str_off = soff;
            htab[slot].str_len = (uint16_t)elen;
            htab[slot].ext_id = (uint16_t)ei;
        }
        cur_ext_count = ei + 1u;
        ep += elen + 1u;
    }
    uint32_t new_ext_start_pos = ext_buf_pos;
    uint32_t new_ext_count = 0;

    NtfsPackResult* res = (NtfsPackResult*)calloc(1, sizeof(NtfsPackResult));
    uint32_t max_out = file_count;
    uint32_t est_blob = file_count * 26u + 4096u;
    uint32_t name_cap = est_blob;
    uint32_t low_cap = est_blob;

    res->name_blob = (uint8_t*)malloc(name_cap);
    res->name_lower_blob = (uint8_t*)malloc(low_cap);
    res->name_offs = (uint32_t*)malloc((size_t)max_out * sizeof(uint32_t));
    res->name_lower_offs = (uint32_t*)malloc((size_t)max_out * sizeof(uint32_t));
    res->dir_ids = (uint32_t*)malloc((size_t)max_out * sizeof(uint32_t));
    res->ext_ids = (uint16_t*)malloc((size_t)max_out * sizeof(uint16_t));

    if (!res || !res->name_blob || !res->name_lower_blob || !res->name_offs ||
        !res->name_lower_offs || !res->dir_ids || !res->ext_ids) {
        free(pairs);
        free(htab);
        free(ext_buf);
        if (res) {
            free(res->name_blob); free(res->name_lower_blob);
            free(res->name_offs); free(res->name_lower_offs);
            free(res->dir_ids); free(res->ext_ids);
            free(res);
        }
        return NULL;
    }

    uint64_t last_frn = UINT64_MAX;
    uint32_t last_did = UINT32_MAX;
    uint32_t out_n = 0;
    uint32_t nb_pos = 0;
    uint32_t lb_pos = 0;

    for (uint32_t i = 0; i < file_count; i++) {
        uint64_t pf = file_pfrns[i];
        uint32_t did;
        if (pf == last_frn) {
            did = last_did;
        } else {
            did = lookup_frn(pairs, valid_count, pf);
            last_frn = pf;
            last_did = did;
        }
        if (did == UINT32_MAX) continue;

        uint32_t bs = file_offs[i];
        uint32_t bl = file_offs[i + 1u] - bs;
        uint32_t wlen = bl / 2u;
        uint32_t worst = wlen * 4u + 8u;

        if ((uint64_t)nb_pos + worst + 4u > (uint64_t)name_cap) {
            if ((uint64_t)base_name_len + nb_pos + worst > (uint64_t)UINT32_MAX - 16u) break;
            if (!grow_buf((void**)&res->name_blob, 1, &name_cap, nb_pos + worst)) break;
        }
        if ((uint64_t)lb_pos + worst + 4u > (uint64_t)low_cap) {
            if ((uint64_t)base_lower_len + lb_pos + worst > (uint64_t)UINT32_MAX - 16u) break;
            if (!grow_buf((void**)&res->name_lower_blob, 1, &low_cap, lb_pos + worst)) break;
        }

        const uint16_t* wp = (const uint16_t*)(file_names + bs);
        uint32_t olen = 0, llen = 0;
        int32_t dot = -1;
        if (!utf16_to_utf8_and_lower(
            wp, wlen,
            res->name_blob + nb_pos, name_cap - nb_pos - 1u,
            res->name_lower_blob + lb_pos, low_cap - lb_pos - 1u,
            &olen, &llen, &dot
        )) {
            continue;
        }

        const uint8_t* low_ptr = res->name_lower_blob + lb_pos;
        uint16_t eid = 0;
        if (dot > 0 && (uint32_t)dot < llen - 1u) {
            const uint8_t* ext_ptr = low_ptr + dot + 1;
            uint32_t ext_len = llen - (uint32_t)dot - 1u;
            if (ext_len > 0 && ext_len <= 64u) {
                uint32_t mask = EXT_HASH_CAP - 1u;
                uint32_t slot = (uint32_t)fnv1a_bytes(ext_ptr, ext_len) & mask;
                for (;;) {
                    ExtSlot* es = &htab[slot];
                    if (es->str_len == 0) {
                        if (cur_ext_count < MAX_EXT_COUNT) {
                            if (ext_buf_pos + ext_len + 1u > ext_buf_cap) {
                                uint32_t nc = ext_buf_cap * 2u + ext_len + 1u;
                                char* nb = (char*)realloc(ext_buf, nc);
                                if (!nb) { eid = 0; break; }
                                ext_buf = nb;
                                ext_buf_cap = nc;
                            }
                            uint32_t soff = ext_buf_pos;
                            memcpy(ext_buf + soff, ext_ptr, ext_len);
                            ext_buf[soff + ext_len] = '\0';
                            ext_buf_pos += ext_len + 1u;
                            es->str_off = soff;
                            es->str_len = (uint16_t)ext_len;
                            es->ext_id = (uint16_t)cur_ext_count;
                            eid = es->ext_id;
                            cur_ext_count++;
                            new_ext_count++;
                        }
                        break;
                    }
                    if (es->str_len == ext_len && memcmp(ext_buf + es->str_off, ext_ptr, ext_len) == 0) {
                        eid = es->ext_id;
                        break;
                    }
                    slot = (slot + 1u) & mask;
                }
            }
        }

        nb_pos += olen;
        res->name_blob[nb_pos++] = 10;
        lb_pos += llen;
        res->name_lower_blob[lb_pos++] = 10;

        res->name_offs[out_n] = base_name_len + nb_pos;
        res->name_lower_offs[out_n] = base_lower_len + lb_pos;
        res->dir_ids[out_n] = did;
        res->ext_ids[out_n] = eid;
        out_n++;
    }

    res->name_blob_len = nb_pos;
    res->name_lower_blob_len = lb_pos;
    res->out_count = out_n;
    res->new_ext_count = new_ext_count;
    res->new_exts_bytes = ext_buf_pos - new_ext_start_pos;
    if (res->new_exts_bytes > 0) {
        res->new_exts_nul = (char*)malloc(res->new_exts_bytes);
        if (res->new_exts_nul) {
            memcpy(res->new_exts_nul, ext_buf + new_ext_start_pos, res->new_exts_bytes);
        }
    }

    free(pairs);
    free(htab);
    free(ext_buf);
    return res;
}

EXPORT NtfsPackResult* ntfs_pack_files(
    const NtfsScanCtx* ctx,
    const uint64_t* valid_frns,
    const uint32_t* valid_dids,
    uint32_t        valid_count,
    const char*     init_exts_nul,
    uint32_t        init_ext_count,
    uint32_t        base_name_len,
    uint32_t        base_lower_len
) {
    if (!ctx) return NULL;
    return ntfs_pack_raw_files(
        ctx->file_pfrns, ctx->file_names, ctx->file_offs, ctx->file_count,
        valid_frns, valid_dids, valid_count,
        init_exts_nul, init_ext_count,
        base_name_len, base_lower_len
    );
}

EXPORT void ntfs_pack_free(NtfsPackResult* res) {
    if (!res) return;
    free(res->name_blob);
    free(res->name_offs);
    free(res->name_lower_blob);
    free(res->name_lower_offs);
    free(res->dir_ids);
    free(res->ext_ids);
    free(res->new_exts_nul);
    free(res);
}

typedef struct {
    int             col;
    int             reverse;
    const uint8_t*  flags;
    const uint8_t*  name_blob;
    const uint32_t* name_offs;
    const uint32_t* dir_ids;
    const uint8_t*  dirs_blob;
    const uint32_t* dirs_offs;
    const int64_t*  sizes;
    const uint32_t* mtimes;
} SortCtx;

static inline int cmp_slice(const uint8_t* blob, uint32_t sa, uint32_t la, uint32_t sb, uint32_t lb) {
    uint32_t m = la < lb ? la : lb;
    int c = m ? memcmp(blob + sa, blob + sb, m) : 0;
    if (c != 0) return c;
    return (la > lb) - (la < lb);
}

static inline int cmp_items(const SortCtx* s, uint32_t a, uint32_t b) {
    int c = 0;
    if (s->col == 0) {
        int da = (s->flags[a] & 2u) ? 0 : 1;
        int db = (s->flags[b] & 2u) ? 0 : 1;
        c = (da > db) - (da < db);
        if (c == 0) {
            uint32_t sa = s->name_offs[a];
            uint32_t la = s->name_offs[a + 1u] - sa - 1u;
            uint32_t sb = s->name_offs[b];
            uint32_t lb = s->name_offs[b + 1u] - sb - 1u;
            c = cmp_slice(s->name_blob, sa, la, sb, lb);
        }
    } else if (s->col == 1) {
        uint32_t dda = s->dir_ids[a];
        uint32_t ddb = s->dir_ids[b];
        if (dda != ddb) {
            uint32_t sa = s->dirs_offs[dda];
            uint32_t la = s->dirs_offs[dda + 1u] - sa;
            uint32_t sb = s->dirs_offs[ddb];
            uint32_t lb = s->dirs_offs[ddb + 1u] - sb;
            c = cmp_slice(s->dirs_blob, sa, la, sb, lb);
        }
        if (c == 0) {
            uint32_t sa = s->name_offs[a];
            uint32_t la = s->name_offs[a + 1u] - sa - 1u;
            uint32_t sb = s->name_offs[b];
            uint32_t lb = s->name_offs[b + 1u] - sb - 1u;
            c = cmp_slice(s->name_blob, sa, la, sb, lb);
        }
    } else if (s->col == 2) {
        int64_t va = (s->flags[a] & 2u) ? -1 : s->sizes[a];
        int64_t vb = (s->flags[b] & 2u) ? -1 : s->sizes[b];
        c = (va > vb) - (va < vb);
    } else {
        uint32_t ma = s->mtimes[a];
        uint32_t mb = s->mtimes[b];
        c = (ma > mb) - (ma < mb);
    }
    if (c == 0) c = (a > b) - (a < b);
    return s->reverse ? -c : c;
}

EXPORT int ahswar_sort_rows(
    uint32_t*       rows,
    uint32_t        n_rows,
    int             col,
    int             reverse,
    const uint8_t*  flags,
    const uint8_t*  name_lower_blob,
    const uint32_t* name_lower_offs,
    const uint32_t* dir_ids,
    const uint8_t*  dirs_lower_blob,
    const uint32_t* dirs_lower_offs,
    const int64_t*  sizes,
    const uint32_t* mtimes,
    volatile int32_t* cancel_flag
) {
    if (!rows || n_rows <= 1u) return 0;
    SortCtx s = {
        col, reverse, flags, name_lower_blob, name_lower_offs,
        dir_ids, dirs_lower_blob, dirs_lower_offs, sizes, mtimes
    };

    uint32_t* tmp = (uint32_t*)malloc((size_t)n_rows * sizeof(uint32_t));
    if (!tmp) return -1;

    const uint32_t RUN = 24u;
    for (uint32_t base = 0; base < n_rows; base += RUN) {
        if (cancel_flag && *cancel_flag) { free(tmp); return -2; }
        uint32_t end = base + RUN;
        if (end > n_rows) end = n_rows;
        for (uint32_t i = base + 1u; i < end; i++) {
            uint32_t key = rows[i];
            uint32_t j = i;
            while (j > base && cmp_items(&s, key, rows[j - 1u]) < 0) {
                rows[j] = rows[j - 1u];
                j--;
            }
            rows[j] = key;
        }
    }

    uint32_t* src = rows;
    uint32_t* dst = tmp;
    for (uint32_t width = RUN; width < n_rows; width *= 2u) {
        for (uint32_t i = 0; i < n_rows; i += 2u * width) {
            if (cancel_flag && *cancel_flag) { free(tmp); return -2; }
            uint32_t mid = i + width;
            if (mid > n_rows) mid = n_rows;
            uint32_t right = i + 2u * width;
            if (right > n_rows) right = n_rows;

            if (mid < right && cmp_items(&s, src[mid - 1u], src[mid]) <= 0) {
                memcpy(dst + i, src + i, (size_t)(right - i) * sizeof(uint32_t));
                continue;
            }
            uint32_t l = i, r = mid, o = i;
            while (l < mid && r < right) {
                if (cmp_items(&s, src[l], src[r]) <= 0) {
                    dst[o++] = src[l++];
                } else {
                    dst[o++] = src[r++];
                }
            }
            while (l < mid) dst[o++] = src[l++];
            while (r < right) dst[o++] = src[r++];
        }
        uint32_t* sw = src;
        src = dst;
        dst = sw;
    }

    if (src != rows) {
        memcpy(rows, src, (size_t)n_rows * sizeof(uint32_t));
    }
    free(tmp);
    return 0;
}

EXPORT void ahswar_fill_range(uint32_t* rows, uint32_t n_rows, uint32_t start, uint32_t step) {
    if (!rows) return;
    uint32_t v = start;
    for (uint32_t i = 0; i < n_rows; i++) {
        rows[i] = v;
        v += step;
    }
}

EXPORT NtfsScanCtx* ntfs_scan_open_mem(
    const uint64_t* dir_frns,
    const uint64_t* dir_pfrns,
    const uint16_t* dir_names,
    const uint32_t* dir_offs,
    uint32_t        dir_count,
    const uint64_t* file_pfrns,
    const uint8_t*  file_names,
    const uint32_t* file_offs,
    uint32_t        file_count
) {
    NtfsScanCtx* ctx = (NtfsScanCtx*)calloc(1, sizeof(NtfsScanCtx));
    if (!ctx) return NULL;
    ctx->vol_handle = INVALID_HANDLE_VALUE;
    ctx->eof = 1;
    ctx->dir_count = dir_count;
    ctx->dir_cap = dir_count ? dir_count : 1u;
    ctx->dir_wpos = dir_count ? dir_offs[dir_count] : 0u;
    ctx->dir_wcap = ctx->dir_wpos ? ctx->dir_wpos : 1u;
    ctx->dir_frns = (uint64_t*)malloc((size_t)ctx->dir_cap * sizeof(uint64_t));
    ctx->dir_pfrns = (uint64_t*)malloc((size_t)ctx->dir_cap * sizeof(uint64_t));
    ctx->dir_offs = (uint32_t*)malloc((size_t)(dir_count + 1u) * sizeof(uint32_t));
    ctx->dir_names = (uint16_t*)malloc((size_t)ctx->dir_wcap * sizeof(uint16_t));

    ctx->file_count = file_count;
    ctx->file_cap = file_count ? file_count : 1u;
    ctx->file_bpos = file_count ? file_offs[file_count] : 0u;
    ctx->file_bcap = ctx->file_bpos ? ctx->file_bpos : 1u;
    ctx->file_pfrns = (uint64_t*)malloc((size_t)ctx->file_cap * sizeof(uint64_t));
    ctx->file_offs = (uint32_t*)malloc((size_t)(file_count + 1u) * sizeof(uint32_t));
    ctx->file_names = (uint8_t*)malloc((size_t)ctx->file_bcap);

    if (!ctx->dir_frns || !ctx->dir_pfrns || !ctx->dir_offs || !ctx->dir_names ||
        !ctx->file_pfrns || !ctx->file_offs || !ctx->file_names) {
        ntfs_scan_close(ctx);
        return NULL;
    }
    if (dir_count) {
        memcpy(ctx->dir_frns, dir_frns, (size_t)dir_count * sizeof(uint64_t));
        memcpy(ctx->dir_pfrns, dir_pfrns, (size_t)dir_count * sizeof(uint64_t));
        memcpy(ctx->dir_offs, dir_offs, (size_t)(dir_count + 1u) * sizeof(uint32_t));
        if (ctx->dir_wpos) memcpy(ctx->dir_names, dir_names, (size_t)ctx->dir_wpos * sizeof(uint16_t));
    } else {
        ctx->dir_offs[0] = 0;
    }
    if (file_count) {
        memcpy(ctx->file_pfrns, file_pfrns, (size_t)file_count * sizeof(uint64_t));
        memcpy(ctx->file_offs, file_offs, (size_t)(file_count + 1u) * sizeof(uint32_t));
        if (ctx->file_bpos) memcpy(ctx->file_names, file_names, (size_t)ctx->file_bpos);
    } else {
        ctx->file_offs[0] = 0;
    }
    return ctx;
}
