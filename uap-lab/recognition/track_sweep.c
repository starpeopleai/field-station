#include <math.h>
#include <stdint.h>

// Inputs are ordered by predicted x. Use the same subtractions as the exact
// rectangular gate. Computing x +/- limit instead can round across a boundary.
// Nonnegative finite radii, sizes and factors follow from valid boxes and the fixed tracker gates.
int sweep(int n, int m, const double *x, const double *y, const double *sz,
          const double *px, const double *py, const double *ts, const double *velocity,
          double radius, double factor, double max_size, double max_velocity,
          int capacity, int32_t *rows, int32_t *cols) {
    int count = 0;
    for (int i = 0; i < n; ++i) {
        double limit = fmax(radius, factor * fmax(sz[i], max_size)) + max_velocity;
        int left = 0, right = m;
        while (left < right) {
            int mid = left + (right - left) / 2;
            if (x[i] - px[mid] > limit) left = mid + 1;
            else right = mid;
        }
        for (int j = left; j < m; ++j) {
            if (px[j] - x[i] > limit) break;
            double bound = fmax(radius, factor * fmax(sz[i], ts[j])) + velocity[j];
            if (fabs(x[i] - px[j]) > bound || fabs(y[i] - py[j]) > bound) continue;
            if (count == capacity) return -1;
            rows[count] = i;
            cols[count++] = j;
        }
    }
    return count;
}
