// Demo Shop catalogue. Every product is made up; the pictures are simple inline SVG drawings.
"use strict";

window.DemoShop = window.DemoShop || {};

(function (shop) {
  const products = [
    {
      id: 1, name: "Canvas Tote Bag", category: "Bags", price: 24, art: "tote",
      colors: ["#f3ead8", "#c9a66b", "#8a6a3b"],
      blurb: "Heavy cotton canvas with long handles.",
      description: "A sturdy everyday tote in undyed cotton canvas. Long handles sit comfortably on the shoulder, and an inside pocket keeps keys where you can find them.",
      facts: { Material: "Cotton canvas", Size: "38 x 42 cm", Care: "Machine wash cold" },
    },
    {
      id: 2, name: "Stoneware Mug", category: "Kitchen", price: 18, art: "mug",
      colors: ["#e3eef7", "#4a7fb5", "#a7c8e6"],
      blurb: "Glazed stoneware, holds 350 ml.",
      description: "A hand-glazed stoneware mug with a wide handle and a heavy base, so it stays put on a busy desk. Every glaze comes out a little different.",
      facts: { Capacity: "350 ml", Material: "Stoneware", Care: "Dishwasher safe" },
    },
    {
      id: 3, name: "Brass Desk Lamp", category: "Home", price: 68, art: "lamp",
      colors: ["#f6efe0", "#3f3a34", "#c99a3b"],
      blurb: "Adjustable arm, warm light.",
      description: "A small desk lamp with a jointed arm and a brushed brass shade. Point it at the page, not at your eyes.",
      facts: { Height: "45 cm", Bulb: "E14, warm white", Cable: "1.8 m with switch" },
    },
    {
      id: 4, name: "Dot-Grid Notebook", category: "Stationery", price: 14, art: "notebook",
      colors: ["#efe9f7", "#6b5aa8", "#3f3170"],
      blurb: "A5, 192 pages, lies flat.",
      description: "A5 notebook with 192 numbered dot-grid pages, a lay-flat binding and an elastic closure. Thick enough paper for fountain pens.",
      facts: { Size: "A5", Pages: "192, numbered", Paper: "100 gsm" },
    },
    {
      id: 5, name: "Ribbed Beanie", category: "Apparel", price: 22, art: "beanie",
      colors: ["#fde8e4", "#d9614c", "#a8402f"],
      blurb: "Soft knit with a turned-up cuff.",
      description: "A warm rib-knit beanie with a deep cuff and a pom-pom on top. One size, stretches to fit.",
      facts: { Material: "Wool blend", Size: "One size", Care: "Hand wash" },
    },
    {
      id: 6, name: "Steel Water Bottle", category: "Outdoor", price: 28, art: "bottle",
      colors: ["#e2f3ef", "#2f8f7a", "#9ad4c5"],
      blurb: "Insulated, keeps cold for 24 hours.",
      description: "A double-walled steel bottle that keeps drinks cold for a day and hot for half of one. The cap seals tight enough to throw in a bag.",
      facts: { Capacity: "750 ml", Material: "Stainless steel", Insulation: "Double wall" },
    },
    {
      id: 7, name: "Terracotta Planter", category: "Home", price: 32, art: "planter",
      colors: ["#f7ece4", "#c76b45", "#9c4f30"],
      blurb: "With a drainage hole and saucer.",
      description: "An unglazed terracotta pot that lets roots breathe, with a drainage hole and a matching saucer. Plant not included.",
      facts: { Diameter: "18 cm", Material: "Terracotta", Includes: "Saucer" },
    },
    {
      id: 8, name: "Pour-Over Kettle", category: "Kitchen", price: 54, art: "kettle",
      colors: ["#ececec", "#4b5563", "#1f2937"],
      blurb: "Gooseneck spout for a steady pour.",
      description: "A stovetop kettle with a narrow gooseneck spout for slow, even pour-over coffee. Works on gas, electric and induction.",
      facts: { Capacity: "1 litre", Hob: "Gas, electric, induction", Finish: "Matte steel" },
    },
    {
      id: 9, name: "Wool Throw", category: "Home", price: 79, art: "throw",
      colors: ["#eef3e6", "#8aa66b", "#5f7a43"],
      blurb: "Striped, with a fringed edge.",
      description: "A soft woven throw with broad stripes and a knotted fringe. Big enough for the sofa, light enough for summer evenings.",
      facts: { Size: "130 x 170 cm", Material: "Lambswool", Care: "Dry clean" },
    },
    {
      id: 10, name: "Soy Candle", category: "Home", price: 19, art: "candle",
      colors: ["#fbf3e2", "#e8dcc4", "#b9925a"],
      blurb: "Cedar and fig, 40 hour burn.",
      description: "A slow-burning soy wax candle in a reusable glass jar, scented with cedar and fig. Trim the wick before each light.",
      facts: { "Burn time": "About 40 hours", Wax: "Soy", Jar: "Reusable glass" },
    },
    {
      id: 11, name: "Daypack", category: "Bags", price: 64, art: "backpack",
      colors: ["#e6ecf5", "#34507a", "#e0a43b"],
      blurb: "20 litres, padded laptop sleeve.",
      description: "A light 20 litre backpack with a padded sleeve for a 15 inch laptop, a front pocket for small things and a water-resistant base.",
      facts: { Volume: "20 litres", Laptop: "Up to 15 inch", Weight: "620 g" },
    },
    {
      id: 12, name: "Wall Clock", category: "Home", price: 45, art: "clock",
      colors: ["#f1ede6", "#26231f", "#b08d57"],
      blurb: "Silent sweep movement.",
      description: "A plain wall clock with a wooden rim and a silent sweep movement, so it never ticks. Runs on one AA battery.",
      facts: { Diameter: "30 cm", Movement: "Silent sweep", Power: "1 x AA" },
    },
  ];

  function clockTicks(ink) {
    let out = "";
    for (let i = 0; i < 12; i++) {
      const a = (i / 12) * Math.PI * 2;
      const r = i % 3 === 0 ? 3.4 : 2.2;
      out += `<circle cx="${(100 + Math.sin(a) * 38).toFixed(1)}" cy="${(80 - Math.cos(a) * 38).toFixed(1)}" r="${r}" fill="${ink}"/>`;
    }
    return out;
  }

  // Each drawing uses the product's colours: [background, main, accent].
  const drawings = {
    tote: (m, a) => `
      <path d="M78 62 C78 28 122 28 122 62" fill="none" stroke="${a}" stroke-width="6" stroke-linecap="round"/>
      <path d="M52 60 H148 L140 138 H60 Z" fill="${m}"/>
      <path d="M52 60 H148 L147 70 H53 Z" fill="${a}" opacity=".35"/>
      <rect x="84" y="88" width="32" height="24" rx="4" fill="#fffaf0" opacity=".85"/>`,
    mug: (m, a) => `
      <path d="M82 46 q-7 -9 0 -17 q7 -8 0 -17 M100 46 q-7 -9 0 -17 q7 -8 0 -17 M118 46 q-7 -9 0 -17 q7 -8 0 -17" fill="none" stroke="${a}" stroke-width="4" stroke-linecap="round"/>
      <path d="M128 74 h8 a17 17 0 0 1 0 34 h-8" fill="none" stroke="${m}" stroke-width="10"/>
      <rect x="62" y="56" width="68" height="80" rx="12" fill="${m}"/>
      <rect x="62" y="72" width="68" height="9" fill="${a}" opacity=".55"/>`,
    lamp: (m, a) => `
      <ellipse cx="146" cy="84" rx="20" ry="9" fill="#fff3c4" opacity=".9"/>
      <rect x="58" y="128" width="64" height="9" rx="4.5" fill="${m}"/>
      <path d="M90 128 L74 86 L120 56" fill="none" stroke="${m}" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="74" cy="86" r="6" fill="${m}"/>
      <path d="M112 44 L150 34 L166 76 L128 82 Z" fill="${a}"/>
      <circle cx="120" cy="56" r="5" fill="${m}"/>`,
    notebook: (m, a) => `
      <rect x="64" y="26" width="80" height="110" rx="7" fill="${m}"/>
      <rect x="64" y="26" width="13" height="110" rx="5" fill="${a}" opacity=".55"/>
      <rect x="128" y="26" width="6" height="110" fill="${a}"/>
      <rect x="86" y="52" width="34" height="22" rx="3" fill="#fff" opacity=".9"/>
      <rect x="92" y="60" width="22" height="3" rx="1.5" fill="${a}" opacity=".6"/>
      <path d="M131 136 v14 l-4 -4 l-4 4 v-14" fill="${a}"/>`,
    beanie: (m, a) => {
      let ribs = "";
      for (let x = 62; x <= 138; x += 10) ribs += `<rect x="${x - 1.5}" y="108" width="3" height="18" rx="1.5" fill="${m}" opacity=".35"/>`;
      return `
      <circle cx="100" cy="40" r="13" fill="${a}"/>
      <path d="M58 112 C58 58 142 58 142 112 Z" fill="${m}"/>
      <path d="M80 70 C76 84 74 98 74 110 M100 62 V110 M120 70 C124 84 126 98 126 110" fill="none" stroke="${a}" stroke-width="3" opacity=".35"/>
      <rect x="52" y="102" width="96" height="30" rx="9" fill="${a}"/>${ribs}`;
    },
    bottle: (m, a) => `
      <rect x="87" y="20" width="26" height="17" rx="5" fill="${a}"/>
      <path d="M90 36 h20 v10 c13 6 18 15 18 27 v58 a8 8 0 0 1 -8 8 h-40 a8 8 0 0 1 -8 -8 v-58 c0 -12 5 -21 18 -27 z" fill="${m}"/>
      <rect x="72" y="84" width="56" height="28" fill="${a}" opacity=".6"/>
      <rect x="80" y="58" width="6" height="68" rx="3" fill="#fff" opacity=".25"/>`,
    planter: (m, a) => `
      <path d="M100 88 C86 72 80 50 88 32 C100 46 104 68 100 88Z" fill="#4f8a5b"/>
      <path d="M100 88 C112 66 128 58 146 60 C138 78 122 88 100 88Z" fill="#6aa874"/>
      <path d="M100 88 C88 78 70 72 56 78 C66 92 84 94 100 88Z" fill="#5c9a68"/>
      <path d="M68 98 H132 L124 140 H76 Z" fill="${m}"/>
      <rect x="62" y="86" width="76" height="14" rx="4" fill="${a}"/>`,
    kettle: (m, a) => `
      <path d="M68 108 C50 98 40 80 34 64" fill="none" stroke="${m}" stroke-width="7" stroke-linecap="round"/>
      <path d="M134 80 C162 80 162 122 136 124" fill="none" stroke="${a}" stroke-width="9" stroke-linecap="round"/>
      <path d="M60 134 C56 98 70 66 100 66 C130 66 144 98 140 134 Z" fill="${m}"/>
      <rect x="80" y="58" width="40" height="10" rx="5" fill="${a}"/>
      <circle cx="100" cy="51" r="7" fill="${a}"/>
      <path d="M78 90 C82 80 88 76 96 74" fill="none" stroke="#fff" stroke-width="4" stroke-linecap="round" opacity=".25"/>`,
    throw: (m, a) => {
      let fringe = "";
      for (let x = 50; x <= 150; x += 8) fringe += `<rect x="${x - 1.5}" y="124" width="3" height="12" rx="1.5" fill="${a}"/>`;
      return `
      <rect x="40" y="50" width="120" height="28" rx="10" fill="${a}" opacity=".45"/>
      <rect x="44" y="66" width="112" height="60" rx="10" fill="${m}"/>
      <rect x="44" y="80" width="112" height="9" fill="${a}"/>
      <rect x="44" y="104" width="112" height="9" fill="${a}"/>
      <rect x="44" y="94" width="112" height="3" fill="#fff" opacity=".5"/>${fringe}`;
    },
    candle: (m, a) => `
      <path d="M100 22 C112 38 112 50 100 56 C88 50 88 38 100 22Z" fill="#f59e0b"/>
      <path d="M100 36 C105 43 105 50 100 53 C95 50 95 43 100 36Z" fill="#fde68a"/>
      <rect x="98.5" y="54" width="3" height="12" fill="#3b3b3b"/>
      <rect x="64" y="64" width="72" height="74" rx="13" fill="${m}"/>
      <rect x="64" y="64" width="72" height="12" rx="6" fill="#fff" opacity=".5"/>
      <rect x="64" y="90" width="72" height="28" fill="${a}"/>
      <rect x="82" y="100" width="36" height="8" rx="4" fill="#fff" opacity=".7"/>`,
    backpack: (m, a) => `
      <path d="M82 42 a18 18 0 0 1 36 0" fill="none" stroke="${m}" stroke-width="7"/>
      <rect x="56" y="38" width="88" height="102" rx="24" fill="${m}"/>
      <rect x="82" y="56" width="36" height="7" rx="3.5" fill="${a}"/>
      <rect x="70" y="88" width="60" height="38" rx="9" fill="${a}"/>
      <rect x="70" y="99" width="60" height="3" fill="${m}" opacity=".45"/>
      <circle cx="122" cy="100.5" r="3" fill="${m}"/>`,
    clock: (m, a) => `
      <circle cx="100" cy="80" r="56" fill="${a}"/>
      <circle cx="100" cy="80" r="47" fill="#fffdf8"/>
      ${clockTicks(m)}
      <path d="M100 80 V48" stroke="${m}" stroke-width="5" stroke-linecap="round"/>
      <path d="M100 80 L121 92" stroke="${m}" stroke-width="6" stroke-linecap="round"/>
      <path d="M100 80 L80 112" stroke="#d9614c" stroke-width="2" stroke-linecap="round"/>
      <circle cx="100" cy="80" r="5" fill="${m}"/>`,
  };

  function artHTML(product, label) {
    const [, main, accent] = product.colors;
    const alt = label === false ? 'aria-hidden="true"' : `role="img" aria-label="${product.name}"`;
    return `<svg viewBox="0 0 200 160" ${alt} xmlns="http://www.w3.org/2000/svg">${drawings[product.art](main, accent)}</svg>`;
  }

  // An art tile: a div with the product's background colour and its drawing.
  function artTile(product, opts) {
    const div = document.createElement("div");
    div.className = "art";
    div.style.background = product.colors[0];
    div.innerHTML = artHTML(product, opts && opts.label);
    return div;
  }

  const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

  shop.products = products;
  shop.byId = (id) => products.find((p) => p.id === Number(id));
  shop.artTile = artTile;
  shop.money = (n) => money.format(n);
})(window.DemoShop);
