#pragma once
// The board's memory, for as long as the program runs: enough to be switched off and on.
#include <map>
#include <string>
#include <string.h>

struct Preferences {
    static std::map<std::string, std::string> &all() { static std::map<std::string, std::string> m; return m; }
    static int &writes() { static int n = 0; return n; }
    std::string in;
    bool   begin(const char *name, bool = false) { in = std::string(name) + "/"; return true; }
    void   end() {}
    size_t getBytes(const char *key, void *to, size_t n) {
        auto it = all().find(in + key);
        if (it == all().end() || it->second.size() > n) return 0;
        memcpy(to, it->second.data(), it->second.size());
        return it->second.size();
    }
    size_t putBytes(const char *key, const void *p, size_t n) {
        all()[in + key] = std::string((const char *)p, n);
        writes()++;
        return n;
    }
};
