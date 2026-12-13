#include <stddef.h>
#include <stdint.h>

// One edge per (box, track). Inputs are the unmodified NumPy float64
// costs. rank maps active columns to Python's lexical track-key order.
// A null rank uses native box-index order for the reverse direction.
static inline int before(double c, intptr_t id, double prev, intptr_t other,
                         const intptr_t *rank) {
    if (other < 0 || c < prev) return 1;
    if (c != prev) return 0;
    return rank ? rank[id] < rank[other] : id < other;
}
static inline void insert(double *score, intptr_t *index, double c,
                          intptr_t id, const intptr_t *rank) {
    if (before(c, id, score[0], index[0], rank)) {
        score[1] = score[0]; index[1] = index[0];
        score[0] = c; index[0] = id;
    } else if (before(c, id, score[1], index[1], rank)) {
        score[1] = c; index[1] = id;
    }
}
// Row and column arrays are produced by the checked sweep and the exact
// distance mask. The reverse array persists across all 128-row tiles.
void retain_two(size_t n, intptr_t first, const int32_t *rows,
                const intptr_t *cols, const double *cost, const intptr_t *rank,
                double *box_cost, intptr_t *box_id,
                double *track_cost, intptr_t *track_id) {
    for (size_t k = 0; k < n; ++k) {
        intptr_t b = first + rows[k], t = cols[k];
        insert(box_cost + 2*b, box_id + 2*b, cost[k], t, rank);
        insert(track_cost + 2*t, track_id + 2*t, cost[k], b, NULL);
    }
}
