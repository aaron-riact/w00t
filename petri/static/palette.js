// Token colours: colour says what kind of thing a token is; a part's shade
// says how far along it is.
//
//   parts      one blue family, darkest for the first state the net's tables
//              move parts through, lightest for the last (s.net.part_states)
//              — on a dark surface the lightest reads first, and done parts
//              are the ones ready to leave;
//   resources  one hue per resource type, assigned alphabetically so a type
//              keeps its colour wherever its tokens go;
//   by-products anything else a net makes — an offcut, a chip — one dim
//              slate, so it is never read as a workpiece.
//
// The hues were validated together, every pair against every other, on the
// place surface (#1a2032): normal-vision separation >= 19.3, colour-blind
// separation >= 6.9 — legal only because every resource token also carries
// its label. Only three resource hues pass beside the parts' blue; a fourth
// resource type takes neutral grey and is told apart by its label alone.

// Blue ramp, steps 500 -> 200: dark-surface ordinal, first state darkest.
export const PART_RAMP = ["#256abf", "#2a78d6", "#3987e5", "#5598e7", "#6da7ec", "#86b6ef", "#9ec5f4"];
export const PART_DEFAULT = "#3987e5";                       // a part with no known state
export const RESOURCE_HUES = ["#c98500", "#d55181", "#008300"]; // yellow, magenta, green
export const RESOURCE_OVERFLOW = "#8892a8";
export const BY_PRODUCT = "#4a5468";
// The kinds a workpiece has; any other kind is a by-product.
export const PART_KINDS = ["part", "token"];

// Build the colouring for a snapshot. Pass the *live* snapshot: its marking
// plus its running instances hold every resource token there is, so the set
// of resource types — and every type's colour — never changes as tokens move.
export function buildPalette(s) {
  const states = (s && s.net && s.net.part_states) || [];
  const stateColour = new Map(states.map((st, i) => [st, states.length === 1
    ? PART_DEFAULT
    : PART_RAMP[Math.round(i * (PART_RAMP.length - 1) / (states.length - 1))]]));

  const types = new Set();
  const visit = (tok) => {
    if (!tok) return;
    if (tok.resource_type) types.add(tok.resource_type);
    for (const p of Object.values(tok.parts || {})) visit(p);
  };
  for (const p of (s && s.net && s.net.places) || []) (p.tokens || []).forEach(visit);
  for (const i of (s && s.instances) || []) (i.consumed || []).forEach(visit);
  const typeColour = new Map([...types].sort().map((t, i) =>
    [t, RESOURCE_HUES[i] || RESOURCE_OVERFLOW]));

  // The colour of a leaf token — a resource or a part. A composite is drawn
  // from its parts, never coloured as a whole.
  const colourOf = (tok) => {
    if (!tok) return PART_DEFAULT;
    if (tok.resource_type) return typeColour.get(tok.resource_type) || RESOURCE_OVERFLOW;
    if (tok.kind && !PART_KINDS.includes(tok.kind)) return BY_PRODUCT;
    return stateColour.get(tok.data && tok.data.state) || PART_DEFAULT;
  };
  return { colourOf, stateColour, typeColour };
}

// Ink for a label on a fill: whichever of white and near-black contrasts more.
export function inkOn(hex) {
  const l = luminance(hex);
  const white = 1.05 / (l + 0.05);
  const black = (l + 0.05) / (luminance("#0b0b0b") + 0.05);
  return white >= black ? "#ffffff" : "#0b0b0b";
}

function luminance(hex) {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

// What a token is made of, for drawing it as rings: the resources in it
// (outermost first, in the order the token names them) and the parts they
// hold. Composites nest; a lone resource is a ring holding nothing.
export function containment(tok) {
  const rings = [], contents = [];
  const visit = (t) => {
    if (!t) return;
    const inner = Object.values(t.parts || {});
    if (t.resource_type) rings.push(t);
    else if (!inner.length) contents.push(t);
    inner.forEach(visit);
  };
  visit(tok);
  return { rings, contents };
}

// The token whose name a ringed token's centre shows: what fills the centre
// — the part a gripper or vise holds — or, when the rings hold nothing, the
// innermost ring itself. The rings' colours already say what holds it.
export function centre(tok) {
  const { rings, contents } = containment(tok);
  return contents[0] || rings[rings.length - 1] || tok;
}
