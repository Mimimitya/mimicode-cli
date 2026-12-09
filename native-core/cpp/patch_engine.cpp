#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <string>
#include <vector>

namespace {

std::string normalize_lf(const std::string& input) {
    std::string out;
    out.reserve(input.size());
    for (size_t i = 0; i < input.size(); ++i) {
        if (input[i] == '\r' && i + 1 < input.size() && input[i + 1] == '\n') {
            continue;
        }
        out.push_back(input[i]);
    }
    return out;
}

std::string trim_copy(const std::string& s) {
    size_t start = 0;
    while (start < s.size() && (s[start] == ' ' || s[start] == '\t' || s[start] == '\r' || s[start] == '\n')) {
        ++start;
    }
    size_t end = s.size();
    while (end > start && (s[end - 1] == ' ' || s[end - 1] == '\t' || s[end - 1] == '\r' || s[end - 1] == '\n')) {
        --end;
    }
    return s.substr(start, end - start);
}

std::vector<std::string> split_lines(const std::string& s) {
    std::vector<std::string> lines;
    std::string cur;
    for (char c : s) {
        if (c == '\n') {
            lines.push_back(cur);
            cur.clear();
        } else {
            cur.push_back(c);
        }
    }
    lines.push_back(cur);
    return lines;
}

char* alloc_cstr(const std::string& s) {
    char* buf = static_cast<char*>(std::malloc(s.size() + 1));
    if (!buf) return nullptr;
    std::memcpy(buf, s.data(), s.size());
    buf[s.size()] = '\0';
    return buf;
}

}  // namespace

extern "C" {

// Fast C++ token estimator (~3.5 UTF-8 chars per token for mixed code & Russian).
int64_t cpp_estimate_tokens(const char* text_ptr, size_t len) {
    if (!text_ptr || len == 0) return 0;
    size_t utf8_chars = 0;
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = static_cast<unsigned char>(text_ptr[i]);
        if ((c & 0xC0) != 0x80) {
            ++utf8_chars;
        }
    }
    int64_t est = static_cast<int64_t>(utf8_chars / 3.5);
    return est > 0 ? est : 1;
}

// High-speed C++17 tolerant patcher:
// 1. Exact match
// 2. CRLF-normalized match
// 3. Trimmed non-empty line-sequence match
// Returns newly allocated string (caller frees via cpp_free_str), or nullptr if not found.
char* cpp_tolerant_replace(
    const char* original_ptr,
    const char* place_ptr,
    const char* replacement_ptr
) {
    if (!original_ptr || !place_ptr || !replacement_ptr) return nullptr;
    std::string original(original_ptr);
    std::string place(place_ptr);
    std::string replacement(replacement_ptr);
    if (place.empty()) return nullptr;

    // 1. Exact match
    size_t pos = original.find(place);
    if (pos != std::string::npos) {
        std::string updated = original;
        updated.replace(pos, place.size(), replacement);
        return alloc_cstr(updated);
    }

    // 2. LF-normalized match
    std::string orig_lf = normalize_lf(original);
    std::string place_lf = normalize_lf(place);
    std::string repl_lf = normalize_lf(replacement);
    pos = orig_lf.find(place_lf);
    if (pos != std::string::npos) {
        std::string updated = orig_lf;
        updated.replace(pos, place_lf.size(), repl_lf);
        return alloc_cstr(updated);
    }

    // 3. Trimmed non-empty line sequence match
    auto orig_lines = split_lines(orig_lf);
    auto place_raw_lines = split_lines(place_lf);
    std::vector<std::string> place_trimmed;
    for (const auto& ln : place_raw_lines) {
        std::string t = trim_copy(ln);
        if (!t.empty()) place_trimmed.push_back(t);
    }
    if (place_trimmed.empty()) return nullptr;

    std::vector<std::pair<size_t, std::string>> non_empty;
    for (size_t i = 0; i < orig_lines.size(); ++i) {
        std::string t = trim_copy(orig_lines[i]);
        if (!t.empty()) non_empty.emplace_back(i, t);
    }

    size_t plen = place_trimmed.size();
    if (non_empty.size() < plen) return nullptr;

    for (size_t i = 0; i + plen <= non_empty.size(); ++i) {
        bool match = true;
        for (size_t j = 0; j < plen; ++j) {
            if (non_empty[i + j].second != place_trimmed[j]) {
                match = false;
                break;
            }
        }
        if (match) {
            size_t start_idx = non_empty[i].first;
            size_t end_idx = non_empty[i + plen - 1].first;
            auto repl_lines = split_lines(repl_lf);

            std::ostringstream oss;
            for (size_t k = 0; k < start_idx; ++k) {
                oss << orig_lines[k] << "\n";
            }
            for (size_t k = 0; k < repl_lines.size(); ++k) {
                oss << repl_lines[k];
                if (k + 1 < repl_lines.size() || end_idx + 1 < orig_lines.size()) {
                    oss << "\n";
                }
            }
            for (size_t k = end_idx + 1; k < orig_lines.size(); ++k) {
                oss << orig_lines[k];
                if (k + 1 < orig_lines.size()) {
                    oss << "\n";
                }
            }
            return alloc_cstr(oss.str());
        }
    }

    return nullptr;
}

void cpp_free_str(char* ptr) {
    if (ptr) std::free(ptr);
}

}  // extern "C"
