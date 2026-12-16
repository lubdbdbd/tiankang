// World-coordinate overlays are shared by the player map and administrator editor.
export function drawMapLayers(map) {
  const ctx = map.ctx, {x, y, s} = map.v;
  map.layerImages ??= new Map();
  ctx.save();
  ctx.translate(x, y); ctx.scale(s, s);
  for (const item of map.edits || []) {
    ctx.save();
    ctx.strokeStyle = item.color === 'none' ? 'transparent' : item.color || '#34584c';
    ctx.fillStyle = !item.fill || item.fill === 'none' ? item.color === 'none' ? 'transparent' : item.color || '#34584c' : item.fill;
    ctx.lineWidth = item.lineWidth || 2;
    ctx.lineCap = 'round'; ctx.lineJoin = 'round';
    if (item.kind === 'stroke' && item.points?.length) {
      ctx.beginPath(); ctx.moveTo(...item.points[0]);
      for (const point of item.points.slice(1)) ctx.lineTo(...point);
      if (item.points.length === 1) ctx.lineTo(item.points[0][0] + .01, item.points[0][1]);
      ctx.stroke();
    } else if (item.kind === 'rect' || item.kind === 'ellipse') {
      ctx.beginPath();
      if (item.kind === 'rect') ctx.rect(item.x, item.y, item.width, item.height);
      else ctx.ellipse(item.x + item.width / 2, item.y + item.height / 2, item.width / 2, item.height / 2, 0, 0, Math.PI * 2);
      if (item.fill && item.fill !== 'none') ctx.fill();
      if (item.lineWidth !== 0) ctx.stroke();
    } else if (item.kind === 'text') {
      ctx.fillStyle = item.color === 'none' ? 'transparent' : item.color || '#34584c';
      ctx.font = `${item.fontSize || 32}px "Noto Serif SC", "SimSun", serif`;
      ctx.textBaseline = 'top';
      for (const [index, line] of String(item.text || '').split('\n').entries()) ctx.fillText(line, item.x, item.y + index * (item.fontSize || 32) * 1.4);
    } else if (item.kind === 'image' && /^[a-f0-9]{64}$/.test(item.assetId || '')) {
      let image = map.layerImages.get(item.assetId);
      if (!image) {
        image = new Image(); image.onload = () => map.schedule();
        image.src = '/api/world/assets/' + item.assetId;
        map.layerImages.set(item.assetId, image);
      }
      if (image.complete && image.naturalWidth) ctx.drawImage(image, item.x, item.y, item.width, item.height);
    }
    ctx.restore();
  }
  ctx.restore();
}
