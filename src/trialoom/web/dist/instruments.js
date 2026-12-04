// Axonometric plates share a projection, like drawings on the same drafting table.
const paints = {
  blue: ["#6084cb", "#344e8e", "#4664a3"],
  clay: ["#ef9871", "#b66247", "#d97a56"],
  mint: ["#9fbca8", "#6a897e", "#82a091"],
  paper: ["#fffaf0", "#d5cdbb", "#e5ddcf"],
  metal: ["#d8dedb", "#8c9b9f", "#b2bfbf"],
};

function draw(canvas) {
  const {width, height} = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const kind = canvas.dataset.instrument;
  const scale = Math.min(width / 143, height / 96);
  ctx.setTransform(ratio * scale, 0, 0, ratio * scale, width * ratio / 2, height * ratio * .72);
  ctx.lineWidth = .75;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  const ink = "#404959";
  const point = ([x, y, z]) => [(x - y) * .87, (x + y) * .43 - z];
  function path(points, fill, stroke = ink) {
    ctx.beginPath();
    points.forEach((p, i) => i ? ctx.lineTo(...point(p)) : ctx.moveTo(...point(p)));
    if (fill) {
      ctx.closePath();
      ctx.fillStyle = fill;
      ctx.fill();
    }
    if (stroke) { ctx.strokeStyle = stroke; ctx.stroke(); }
  }
  function box(x, y, z, w, d, h, color = "paper") {
    const [top, front, side] = paints[color];
    const X = x + w, Y = y + d, Z = z + h;
    path([[x,Y,z],[X,Y,z],[X,Y,Z],[x,Y,Z]], front);
    path([[X,Y,z],[X,y,z],[X,y,Z],[X,Y,Z]], side);
    path([[x,y,Z],[X,y,Z],[X,Y,Z],[x,Y,Z]], top);
  }
  function patch(x, y, z, w, d, color) {
    path([[x,y,z],[x+w,y,z],[x+w,y+d,z],[x,y+d,z]], color, null);
  }
  function guides() {
    ctx.save();
    ctx.lineWidth = .45;
    ctx.setLineDash([2, 3]);
    path([[-54,0,0],[54,0,0]], null, "#8992a1");
    path([[0,-53,0],[0,53,0]], null, "#8992a1");
    ctx.restore();
    ctx.beginPath();
    ctx.ellipse(3, 4, 38, 11, 0, 0, 2 * Math.PI);
    ctx.fillStyle = "#3a466411";
    ctx.fill();
  }
  guides();
  if (kind === "calendar") {
    box(-28,-10,0,56,21,3,"blue");
    box(-25,-3,3,50,5,35);
    box(-25,-3,32,50,5,7,"clay");
    for (let x = -18; x <= 15; x += 10) {
      for (let z = 10; z <= 22; z += 8) {
        path([[x,2,z],[x+6,2,z],[x+6,2,z+4],[x,2,z+4]],
          x === 2 && z === 18 ? paints.clay[0] : paints.blue[0], null);
      }
    }
    for (const x of [-18,-7,6,17]) box(x,-2,36,2,2,7,"metal");
  } else if (kind === "tickets") {
    box(-26,-17,0,49,34,6,"blue");
    box(-25,-16,6,47,2,9,"blue");
    for (let i = 0; i < 3; i++) {
      const x = -22 + i*2, y = -12 - i*3, z = 7 + i*5;
      box(x,y,z,41,24,1.6);
      patch(x+3,y+4,z+1.6,5,16,paints.clay[0]);
      for (let j=0;j<3;j++) patch(x+12,y+5+j*5,z+1.6,20-j*3,1.2,ink);
    }
  } else if (kind === "ledger") {
    box(-25,-18,0,50,36,2,"paper");
    for (let i=0;i<4;i++) patch(-20,-13+i*7,2,22,1,paints.metal[1]);
    box(-11,-14,3,31,22,5,"clay");
    box(-9,-12,8,27,18,2,"paper");
    box(-3,-8,10,14,10,14,"blue");
    box(-9,-11,24,27,16,6,"blue");
  } else if (kind === "parcel") {
    box(-23,-18,0,46,36,28,"clay");
    patch(-3,-18,28,8,36,paints.paper[0]);
    path([[-3,18,28],[5,18,28],[5,18,16],[-3,18,16]],paints.paper[0],null);
    path([[9,18,6],[19,18,6],[19,18,14],[9,18,14]],paints.paper[0]);
    for (const x of [11,12,14,17]) path([[x,18,8],[x,18,12]],null,ink);
  } else if (kind === "access") {
    box(-24,-14,0,51,29,3,"mint");
    box(-26,-11,8,49,31,2);
    patch(-23,-8,10,15,23,paints.blue[0]);
    patch(-18,-4,10,5,6,paints.paper[0]);
    patch(-20,4,10,9,7,paints.paper[0]);
    for (let j=0;j<3;j++) patch(-3,-5+j*6,10,18-j*3,1.5,ink);
    box(4,-17,10,9,11,2,"clay");
  } else if (kind === "draft") {
    path([[-28,-15,0],[28,-15,0],[-28,24,0]],paints.clay[0]);
    path([[-20,-8,0],[6,-8,0],[-20,10,0]],paints.paper[0]);
    box(-28,16,3,55,6,3,"blue");
    for(let x=-24;x<22;x+=4) path([[x,16,6],[x,19,6]],null,"#fffaf0");
  } else {
    box(-22,-19,-3,44,38,4,"blue");
    for(const x of [-18,18]) for(const y of [-15,15]) path([[x,y,1],[x,y,40]],null,"#8b929c");
    box(-21,-18,9,42,36,3,"paper");
    box(-8,-7,19,16,14,10,"clay");
    if (canvas.closest(".cover-plate")) {
      // A small inspection rabbit lives below the removable top plate.
      box(-4,0,29,8,5,5,"paper");
      box(-4,0,34,2,2,5,"paper");
      box(1,0,34,2,2,6,"paper");
      path([[1,5,32],[2,5,32]],null,ink);
    }
    box(-19,-16,42,38,32,3,"blue");
    patch(-10,-8,45,20,16,paints.paper[0]);
    for(const x of [-16,15]) for(const y of [-13,12]) patch(x,y,45,2,2,paints.metal[0]);
  }
}

const sizes = new ResizeObserver(entries => entries.forEach(({target}) => draw(target)));
function canvases(node) {
  if (node.nodeType !== Node.ELEMENT_NODE) return [];
  return node.matches("canvas.instrument") ? [node] : node.querySelectorAll("canvas.instrument");
}
new MutationObserver(records => {
  for (const record of records) {
    for (const node of record.removedNodes) for (const canvas of canvases(node)) sizes.unobserve(canvas);
    for (const node of record.addedNodes) for (const canvas of canvases(node)) sizes.observe(canvas);
  }
}).observe(document.body, {childList:true, subtree:true});
document.querySelectorAll("canvas.instrument").forEach(canvas => sizes.observe(canvas));
