// Where n tokens go inside a round place, and how big they can be.
//
// As big as fits: one token sits alone at the centre, capped so the place
// still reads as a place; two to four sit on a circle, each as large as it
// can be while staying inside the place (leaving `margin` for the age ring)
// and clear of its neighbours by `gap`.

export function tokenLayout(n, R, { margin = 2.5, gap = 2, max = 15 } = {}) {
  if (n <= 0) return [];
  if (n === 1) return [{ x: 0, y: 0, r: Math.min(max, R - margin) }];
  // Centres at distance d on a circle; neighbours are a chord 2·d·sin(π/n)
  // apart. Largest r with d + r + margin <= R and chord >= 2r + gap.
  const s = Math.sin(Math.PI / n);
  const r = Math.min(max, ((R - margin) * s - gap / 2) / (1 + s));
  const d = R - margin - r;
  return Array.from({ length: n }, (_, i) => {
    const a = (i / n) * Math.PI * 2 - Math.PI / 2;
    return { x: Math.cos(a) * d, y: Math.sin(a) * d, r };
  });
}
