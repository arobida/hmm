/* The account name of `uid`, for hmm. getpwuid_r is POSIX; struct passwd differs per system,
   so it is read here and not from Blood. Writes the name into `out` and returns its length, or 0. */
#include <pwd.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/types.h>

int32_t hmm_user_name(uint32_t uid, uint8_t *out, size_t len) {
    struct passwd entry, *found = NULL;
    char scratch[16384];
    if (getpwuid_r((uid_t)uid, &entry, scratch, sizeof scratch, &found) != 0 || found == NULL) return 0;
    size_t n = strlen(found->pw_name);
    if (n > len) return 0;
    memcpy(out, found->pw_name, n);
    return (int32_t)n;
}
