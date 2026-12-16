"""Extract PSD Bezier shapes and editable labels; trace raster-only geography.

Source reference: https://psd-tools.readthedocs.io/en/latest/reference/psd_tools.api.shape.html
The source PSD and the verified raster delivery are never modified.
"""
from pathlib import Path
import hashlib
import html
import json
import sys

SITE=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(SITE/'.vector-deps'),str(SITE/'.python-deps')]
import cv2
import numpy as np
from PIL import Image
from psd_tools import PSDImage
from psd_tools.constants import Tag

Image.MAX_IMAGE_PIXELS=None

def val(v,default=None):return getattr(v,'value',v) if v is not None else default
def rgb(d,default='#000000'):
    if d is None:return default
    d=d.get(b'Clr ',d)
    if b'Rd  ' not in d:return default
    return '#'+''.join('%02x'%max(0,min(255,round(float(val(d[k]))))) for k in (b'Rd  ',b'Grn ',b'Bl  '))
def num(x):return str(round(float(x),3)).rstrip('0').rstrip('.') if float(x)!=int(x) else str(int(x))
def write(p,data):
    temp=p.with_suffix(p.suffix+'.tmp');temp.write_text(json.dumps(data,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8');temp.replace(p)

def shape_path(layer,w,h):
    paths=[]
    def pt(point):return num(point[1]*w-layer.left)+' '+num(point[0]*h-layer.top)
    for sub in layer.vector_mask.paths:
        if not sub:continue
        paths.append('M'+pt(sub[0].anchor))
        pairs=list(zip(sub,sub[1:]))+([(sub[-1],sub[0])] if sub.is_closed() else [])
        for a,b in pairs:
            if a.leaving==a.anchor and b.preceding==b.anchor:paths.append('L'+pt(b.anchor))
            else:paths.append('C'+pt(a.leaving)+' '+pt(b.preceding)+' '+pt(b.anchor))
        if sub.is_closed():paths.append('Z')
    return ' '.join(paths)

def raster_paths(layer):
    image=layer.topil()
    if image is None:return []
    image=image.convert('RGBA')
    extrema=image.getextrema()
    if all(lo==hi for lo,hi in extrema):
        return [{'kind':'rect','color':'#%02x%02x%02x'%tuple(lo for lo,hi in extrema[:3]),'fill':'#%02x%02x%02x'%tuple(lo for lo,hi in extrema[:3]),'lineWidth':0}]
    alpha=np.asarray(image.getchannel('A'))>96
    quant=image.convert('RGB').quantize(colors=8,method=Image.Quantize.FASTOCTREE)
    indices=np.asarray(quant);palette=quant.getpalette();out=[]
    for idx in np.unique(indices[alpha]):
        mask=np.uint8((indices==idx)&alpha)*255
        contours,_=cv2.findContours(mask,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
        paths=[]
        for contour in contours:
            if cv2.contourArea(contour)<.4:continue
            points=cv2.approxPolyDP(contour,.45,True).reshape(-1,2)
            if len(points)<3:continue
            paths.append('M'+' L'.join(str(int(x))+' '+str(int(y)) for x,y in points)+' Z')
        if paths:
            color='#%02x%02x%02x'%tuple(palette[int(idx)*3:int(idx)*3+3])
            out.append({'kind':'path','path':' '.join(paths),'color':color,'fill':color,'lineWidth':0,'fillRule':'evenodd'})
    return out

def label(layer):
    engine=layer.engine_dict
    styles=engine['StyleRun']['RunArray']
    style=styles[0]['StyleSheet']['StyleSheetData']
    size=float(val(style.get('FontSize'),20))
    contents=layer.text.replace('\r','\n').strip()
    fill=style.get('FillColor')
    color='#000000'
    if fill:
        values=[float(val(v)) for v in fill['Values']]
        color='#'+''.join('%02x'%max(0,min(255,round(v*255))) for v in values[1:4])
    vertical=int(val(engine.get('Rendered',{}).get('Shapes',{}).get('WritingDirection'),0))==2
    return {'kind':'text','text':contents,'fontSize':size,'color':color,'vertical':vertical,
            'fontFamily':'KingHwaOldSong','lineWidth':0,'fill':'none'}

def svg(objects,w,h):
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="天康城全圖">']
    for o in objects:
        if o.get('hidden'):continue
        attr=f'id="{o["id"]}" data-layer="{o["sourceLayerId"]}" opacity="{num(o["opacity"])}"'
        if o['kind']=='text':
            style=f'font-family="KingHwaOldSong,SimSun,serif" font-size="{num(o["fontSize"])}" fill="{o["color"]}"'
            parts.append(f'<g {attr} data-text="{html.escape(o["text"],quote=True)}">')
            if o['vertical']:
                columns=o['text'].split('\n')
                for col,line in enumerate(columns):
                    cx=o['x']+o['width']-o['fontSize']/2-col*o['fontSize']*1.2 if len(columns)>1 else o['x']+o['width']/2
                    for i,c in enumerate(line):
                        parts.append(f'<text x="{num(cx)}" y="{num(o["y"]+(i+.83)*o["fontSize"])}" text-anchor="middle" {style}>{html.escape(c)}</text>')
            else:
                for i,line in enumerate(o['text'].split('\n')):
                    parts.append(f'<text x="{num(o["x"])}" y="{num(o["y"]+(i*1.2+.83)*o["fontSize"])}" {style}>{html.escape(line)}</text>')
            parts.append('</g>')
        elif o['kind']=='rect':
            parts.append(f'<rect {attr} x="{num(o["x"])}" y="{num(o["y"])}" width="{num(o["width"])}" height="{num(o["height"])}" fill="{o["fill"]}"/>')
        else:
            parts.append(f'<path {attr} transform="translate({num(o["x"])} {num(o["y"])})" d="{o["path"]}" fill="{o["fill"]}" stroke="{o["color"] if o["lineWidth"] else "none"}" stroke-width="{num(o["lineWidth"])}" fill-rule="evenodd"/>')
    parts.append('</svg>')
    return '\n'.join(parts)

def main():
    source=SITE.parent/'地图.psd';fingerprint=hashlib.sha256(source.read_bytes()).hexdigest()
    psd=PSDImage.open(source);objects=[];layers=[]
    def visit(group,parent_visible=True,parent_opacity=1):
        for layer in group:
            visible=parent_visible and layer.visible and layer.opacity>0
            opacity=parent_opacity*layer.opacity/255
            row={'id':'psd-'+str(layer.layer_id),'name':layer.name,'kind':layer.kind,'visible':visible,'bbox':list(layer.bbox)}
            layers.append(row)
            if layer.is_group():visit(layer,visible,opacity);continue
            generated=[]
            if layer.kind=='shape':
                stroke=layer.stroke
                color=rgb(stroke.content if stroke else None)
                fill=rgb(layer.tagged_blocks.get_data(Tag.SOLID_COLOR_SHEET_SETTING) or layer.tagged_blocks.get_data(Tag.VECTOR_STROKE_CONTENT_DATA))
                generated=[{'kind':'path','path':shape_path(layer,psd.width,psd.height),'color':color,
                            'lineWidth':float(stroke.line_width) if stroke and stroke.enabled else 0,
                            'fill':fill if not stroke or stroke.fill_enabled else 'none','fillRule':'evenodd'}]
            elif layer.kind=='pixel':generated=raster_paths(layer)
            elif layer.kind=='type' and layer.text.strip():generated=[label(layer)]
            for index,obj in enumerate(generated):
                obj.update(id=row['id']+('-'+str(index) if len(generated)>1 else ''),sourceLayerId=row['id'],name=layer.name,
                    x=layer.left,y=layer.top,width=max(1,layer.width),height=max(1,layer.height),
                    originalWidth=max(1,layer.width),originalHeight=max(1,layer.height),opacity=opacity,
                    hidden=not visible or layer.layer_id in (96,98),sourceKind=layer.kind)
                objects.append(obj)
            print(json.dumps({'layer':row['id'],'kind':layer.kind,'objects':len(generated)}),flush=True)
    visit(psd)
    document={'schemaVersion':1,'sourceSha256':fingerprint,'width':psd.width,'height':psd.height,
        'coordinateSystem':'PSD document pixels, top-left origin','objects':objects,'sourceLayers':layers}
    write(SITE/'data/map-vectors.json',document)
    (SITE/'public/map-vectors.svg').write_text(svg(objects,psd.width,psd.height),encoding='utf-8')
    proof={'sourceSha256':fingerprint,'sourceUnchanged':hashlib.sha256(source.read_bytes()).hexdigest()==fingerprint,
        'sourceLayers':len(layers),'objects':len(objects),'nativeShapeLayers':sum(r['kind']=='shape' for r in layers),
        'editableTextObjects':sum(o['kind']=='text' for o in objects),'rasterLayersTraced':sum(r['kind']=='pixel' for r in layers),
        'embeddedRasterImages':0,'jsonBytes':(SITE/'data/map-vectors.json').stat().st_size,'svgBytes':(SITE/'public/map-vectors.svg').stat().st_size}
    write(SITE/'sources/vector-map-verification.json',proof)
    print(json.dumps(proof),flush=True)

if __name__=='__main__':main()
