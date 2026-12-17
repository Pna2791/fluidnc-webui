"""Height map of the board, stored in machine coordinates."""
import math

class Mesh:
    def __init__(self, xs, ys, z):
        self.xs, self.ys, self.z = xs, ys, z   # z[row y][column x]

    @staticmethod
    def axis(lo, hi, step):
        n = max(1, math.ceil((hi-lo)/step - 1e-9))
        return [lo + (hi-lo)*i/n for i in range(n+1)]

    def outside(self, x, y):
        """Distance (mm) beyond the scanned area, 0 when inside."""
        return max(self.xs[0]-x, x-self.xs[-1], self.ys[0]-y, y-self.ys[-1], 0)

    def height(self, x, y):
        """Bilinear interpolation, clamped at the edges."""
        def cell(a, v):
            v = min(max(v, a[0]), a[-1])
            i = min(int((v-a[0])/(a[-1]-a[0])*(len(a)-1)), len(a)-2)
            return i, (v-a[i])/(a[i+1]-a[i])
        (i, u), (j, v) = cell(self.xs, x), cell(self.ys, y)
        a, b = self.z[j], self.z[j+1]
        return (a[i]*(1-u)+a[i+1]*u)*(1-v) + (b[i]*(1-u)+b[i+1]*u)*v

    def worst_step(self):
        """Largest height change between neighbouring points: shows bad readings."""
        r = [abs(a-b) for row in self.z for a, b in zip(row, row[1:])]
        c = [abs(a-b) for p, q in zip(self.z, self.z[1:]) for a, b in zip(p, q)]
        return max(r+c)
