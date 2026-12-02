"""Render the presentation E-R diagrams from the repository's Draw.io model.

SVG generation uses the standard library. Updating a PPTX also requires
python-pptx, Node.js, and sharp with Chinese fonts available to its renderer.
"""

from argparse import ArgumentParser
from dataclasses import dataclass
from html import unescape
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET


HERE = Path(__file__).resolve().parent
WIDTH, HEIGHT = 1440, 500
SVG_NS = 'http://www.w3.org/2000/svg'
SVG_BLIP_NS = 'http://schemas.microsoft.com/office/drawing/2016/SVG/main'
OFFICE_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
SVG_EXTENSION = '{96DAC541-7B7A-43D3-8B79-37D633B846F1}'

GREEN, DEEP, MINT = '#087445', '#075335', '#EAF4ED'
INK, MUTED, LINE, BORDER = '#193329', '#526A60', '#628375', '#BCD0C4'
WHITE, STRIPE, PAPER = '#FFFFFF', '#F3F8F5', '#FAFCFA'
RUST, SAND, WARM_LINE = '#93431C', '#FAEEE5', '#A35B34'
FONT = "Microsoft YaHei, Microsoft YaHei UI, Noto Sans CJK SC, sans-serif"
MONO = "Consolas, DejaVu Sans Mono, monospace"

CARD_NAMES = {
    'datasets': '数据集', 'images': '图片主记录', 'image_files': '原图与缩略图',
    'image_capture': '拍摄信息', 'image_embeddings': '按模型保存向量',
    'image_tags': '图片与标签', 'image_revisions': '修订记录',
    'database_nodes': '存储节点', 'fragments': '逻辑分片与属主',
    'dataset_shards': '数据集的分片路由', 'import_assignments': '导入位置固定',
    'config': '集群配置', 'categories': '类别字典', 'cameras': '相机字典',
    'lenses': '镜头字典', 'tags': '标签字典',
}
CARDINALITY = {'ERmandOne': '1', 'ERzeroToOne': '0..1', 'ERzeroToMany': '0..*'}


@dataclass(frozen=True)
class Field:
    key: str
    name: str
    kind: str = ''


@dataclass(frozen=True)
class Table:
    name: str
    x: int
    y: int
    w: int
    fields: tuple[str, ...]
    emphasis: str = 'normal'
    label: str = ''
    compact: bool = False


class Diagram:
    def __init__(self, page, title, description):
        cells = list(page.findall('.//mxCell'))
        self.tables = {c.get('id') for c in cells if c.get('vertex') == '1' and c.get('parent') == '1'}
        self.fields = {}
        self.relations = {}
        for cell in cells:
            ident = cell.get('id')
            if '-field-' in ident:
                entity, name = ident.split('-field-', 1)
                label = unescape(re.sub('<[^>]*>', ' ', cell.get('value', '')))
                tokens = ' '.join(label.split())
                match = re.fullmatch(
                    r'(?:(PK\s*/\s*FK|PK|FK|UK) )?([a-z_][a-z_0-9]*)(?: (INTEGER|TEXT|REAL|BLOB))?', tokens)
                if not match or match[2] != name:
                    raise ValueError(f'Unrecognized field label: {ident}: {tokens}')
                key, field, kind = match.groups()
                self.fields[entity, name] = Field((key or '').replace(' ', ''), field, kind or '')
            if cell.get('edge') == '1':
                self.relations[ident] = cell
        self.used_relations = set()
        self.svg = ET.Element('svg', {
            'xmlns': SVG_NS, 'width': str(WIDTH), 'height': str(HEIGHT),
            'viewBox': f'0 0 {WIDTH} {HEIGHT}', 'role': 'img',
            'aria-labelledby': 'diagram-title diagram-description',
        })
        self.add('title', id='diagram-title').text = title
        self.add('desc', id='diagram-description').text = description
        self.edges = self.add('g', id='relationships')
        self.cards = self.add('g', id='entities')

    def add(self, tag, parent=None, **attrs):
        dest = self.svg if parent is None else parent
        return ET.SubElement(dest, tag, {k.replace('_', '-'): str(v) for k, v in attrs.items()})

    def rect(self, parent, x, y, w, h, fill, **attrs):
        return self.add('rect', parent, x=x, y=y, width=w, height=h, fill=fill, **attrs)

    def text(self, parent, value, x, y, *, size=18, color=INK, family=FONT, weight=400, anchor='start'):
        self.add('text', parent, x=x, y=y, fill=color, font_family=family, font_size=size,
                 font_weight=weight, text_anchor=anchor).text = value

    def wire(self, points, *, dashed=False):
        extra = {'stroke_dasharray': '7 6'} if dashed else {}
        self.add('polyline', self.edges, points=' '.join(f'{x},{y}' for x, y in points),
                 stroke=WARM_LINE if dashed else LINE, fill='none', stroke_width=2.4,
                 stroke_linecap='round', stroke_linejoin='round', **extra)

    def mark(self, value, x, y, *, dashed=False):
        w = 22 if value == '1' else 43
        fill, ink = (SAND, RUST) if dashed else (WHITE, DEEP)
        self.rect(self.edges, x-w/2, y-11, w, 22, fill, rx=6)
        self.text(self.edges, value, x, y+5, size=15, color=ink, family=MONO, weight=700, anchor='middle')

    def relation(self, ident, source, target, points, source_mark, target_mark):
        model = self.relations[ident]
        if (source, target) != (model.get('source'), model.get('target')):
            raise ValueError(f'E-R relationship endpoints drifted: {ident}')
        self.used_relations.add(ident)
        style = dict(p.split('=', 1) for p in model.get('style').split(';') if '=' in p)
        dashed = style.get('dashed') == '1'
        self.wire(points, dashed=dashed)
        if source_mark:
            self.mark(CARDINALITY[style['startArrow']], *source_mark, dashed=dashed)
        if target_mark:
            self.mark(CARDINALITY[style['endArrow']], *target_mark, dashed=dashed)

    def table(self, entity):
        assert entity.name in self.tables, entity.name
        x, y, w = entity.x, entity.y, entity.w
        header, row = (42, 23) if entity.compact else (49, 27)
        h = header+row*len(entity.fields)+4
        assert 0 <= x < x+w <= WIDTH and 0 <= y < y+h <= HEIGHT, entity
        group = self.add('g', self.cards, id=f'table-{entity.name}')
        bg, border, title, caption = {
            'normal': (MINT,BORDER,DEEP,MUTED),
            'main': (GREEN,GREEN,WHITE,'#D7F2E4'),
            'external': (SAND,WARM_LINE,RUST,RUST),
        }[entity.emphasis]
        self.rect(group,x,y,w,h,WHITE,rx=10)
        self.rect(group,x,y,w,header,bg,rx=10)
        self.rect(group,x,y+header-10,w,10,bg)
        name_y, name_size = (19,19.5) if entity.compact else (22,20.5)
        caption_y, caption_size = (35,13.0) if entity.compact else (41,14.2)
        self.text(group,entity.name,x+13,y+name_y,size=name_size,color=title,family=MONO,weight=700)
        self.text(group,entity.label or CARD_NAMES[entity.name],x+14,y+caption_y,size=caption_size,color=caption)
        for i,names in enumerate(entity.fields):
            fields = [self.fields[entity.name,n] for n in names.split('+')]
            ry = y+header+i*row
            if i % 2:
                self.rect(group,x+1,ry,w-2,row,STRIPE)
            first = fields[0]
            combined = ' · '.join(f.name for f in fields)
            key, kind = first.key, first.kind if len(fields)==1 else ''
            if key:
                fill, ink = (SAND,RUST) if key=='FK' else ('#D6EDE0',DEEP)
                pill = {'PK/FK':51,'UK':32,'PK':32,'FK':32}[key]
                self.rect(group,x+12,ry+4,pill,row-8,fill,rx=4)
                self.text(group,key,x+12+pill/2,ry+row-7,size=13,color=ink,family=MONO,weight=700,anchor='middle')
            left = x+72 if key else x+14
            self.text(group,combined,left,ry+row-6,size=18.1,color=INK,family=MONO,weight=700 if key else 400)
            if kind and w >= 278:
                self.text(group,kind.lower(),x+w-13,ry+row-7,size=13.2,color=MUTED,family=MONO,anchor='end')
        self.rect(group,x,y,w,h,'none',stroke=border,stroke_width=1.5,rx=10,
                  **({'stroke_dasharray':'6 4'} if entity.emphasis=='external' else {}))

    def save(self, path):
        assert self.used_relations == set(self.relations), set(self.relations)-self.used_relations
        ET.indent(self.svg)
        ET.ElementTree(self.svg).write(path,encoding='utf-8',xml_declaration=True)


def global_model(page):
    g = Diagram(page,'图库全局概念 E-R 图',
                '数据集收录图片。全局图片编号关联原图、拍摄信息、模型向量、标签和修订。')
    g.relation('dataset-images','datasets','images',[(520,100),(640,100)],(538,83),(613,83))
    g.text(g.edges,'收录',580,126,size=17,color=MUTED,anchor='middle')
    g.table(Table('datasets',208,43,312,('name',)))
    g.table(Table('images',640,18,374,('id','dataset','category','filename','revision'),'main'))
    columns = [
        ('image_files',('image_id','content','thumbnail')),
        ('image_capture',('image_id','captured_at','camera_model')),
        ('image_embeddings',('image_id','model','vector')),
        ('image_tags',('image_id','tag')),
        ('image_revisions',('image_id','revision','action')),
    ]
    # Branches share the parent side and terminate at separate child tables.
    parent_x, trunk_y = 827, 259
    g.wire([(parent_x,206),(parent_x,trunk_y)])
    g.wire([(146,trunk_y),(1294,trunk_y)])
    g.mark('1',parent_x+18,225)
    for i,(name,fields) in enumerate(columns):
        x=12+287*i
        center=x+134
        g.relation(f'images-{name}','images',name,[(center,trunk_y),(center,323)],None,(center+27,300))
        g.table(Table(name,x,323,268,fields))
    return g


def catalog_model(page):
    g = Diagram(page,'协调目录库 E-R 图',
                '同库外键连接数据集、写入和查询覆盖、逻辑分片及节点。橙色虚线表示应用维护的跨库引用。')
    g.rect(g.edges,795,297,622,186,SAND,rx=14)
    g.text(g.edges,'存储节点库',815,325,size=16,color=RUST,weight=700)
    g.text(g.edges,'协调目录库 · catalog.sqlite',20,25,size=17,color=DEEP,weight=700)
    g.relation('datasets-dataset_shards','datasets','dataset_shards',[(267,105),(352,105)],(281,86),(326,86))
    g.relation('fragments-dataset_shards','fragments','dataset_shards',[(794,105),(694,105)],(777,86),(717,86))
    g.relation('database_nodes-fragments','database_nodes','fragments',[(1180,105),(1092,105)],(1164,86),(1117,86))
    g.relation('fragments-import_assignments','fragments','import_assignments',
               [(859,185),(859,254),(523,254),(523,337)],(880,208),(553,313))
    g.relation('fragments-images','fragments','images',
               [(1002,185),(1002,270),(1091,270),(1091,350)],(1021,210),(1120,328))
    entities = [
        Table('datasets',20,53,247,('name',)),
        Table('dataset_shards',352,53,342,('dataset','shard','write_enabled','query_enabled','legacy_write'),'main'),
        Table('fragments',794,51,298,('id','node_id','route_dirty'),'main'),
        Table('database_nodes',1180,53,237,('id','site')),
        Table('config',20,337,247,('key','value')),
        Table('import_assignments',352,337,342,('record_key','shard')),
        Table('images',906,350,373,('shard',),'external','应用维护的分片引用'),
    ]
    for entity in entities:
        g.table(entity)
    return g


def storage_model(page):
    g = Diagram(page,'单个存储节点 E-R 图',
                '节点内的十一张表按本地外键关联，图片主记录、文件、向量及其他依赖行同节点存储。')
    edges = [
        ('fk-images-dataset_id','datasets','images',[(259,64),(306,64),(306,102),(371,102)],(273,47),(342,83)),
        ('fk-images-category_id','categories','images',[(259,165),(371,165)],(275,149),(341,149)),
        ('fk-image_capture-camera_id','cameras','image_capture',[(259,322),(311,322),(311,345),(371,345)],(285,305),(346,325)),
        ('fk-image_capture-lens_id','lenses','image_capture',[(259,435),(307,435),(307,414),(371,414)],(286,450),(344,433)),
        ('fk-image_capture-image_id','images','image_capture',[(528,238),(528,309)],(545,257),(555,289)),
        ('fk-image_files-image_id','images','image_files',[(685,81),(729,81),(729,67),(815,67)],(699,64),(788,48)),
        ('fk-image_embeddings-image_id','images','image_embeddings',[(685,109),(764,109),(764,189),(815,189)],(702,102),(791,170)),
        ('fk-image_tags-image_id','images','image_tags',[(685,160),(731,160),(731,340),(815,340)],(700,144),(789,322)),
        ('fk-image_revisions-image_id','images','image_revisions',[(685,216),(699,216),(699,446),(815,446)],(704,201),(788,428)),
        ('fk-image_tags-tag_id','tags','image_tags',[(1249,340),(1169,340)],(1234,324),(1195,324)),
    ]
    for ident,source,target,points,a,b in edges:
        g.relation(ident,source,target,points,a,b)
    entities = [
        Table('datasets',15,12,244,('id','name'),compact=True),
        Table('categories',15,119,244,('id','name'),compact=True),
        Table('cameras',15,277,244,('id','make+model'),compact=True),
        Table('lenses',15,391,244,('id','make+model'),compact=True),
        Table('images',371,54,314,('id','shard','filename','dataset_id','category_id','revision'),'main',compact=True),
        Table('image_capture',371,309,314,('image_id','camera_id','lens_id','captured_at','source'),compact=True),
        Table('image_files',815,8,354,('image_id','content','thumbnail'),compact=True),
        Table('image_embeddings',815,134,354,('image_id','model','dimension','vector'),'main',compact=True),
        Table('image_tags',815,282,354,('image_id','tag_id'),compact=True),
        Table('tags',1249,282,176,('id','name'),compact=True),
        Table('image_revisions',815,384,354,('image_id','revision','action'),compact=True),
    ]
    for entity in entities:
        g.table(entity)
    return g


FIGURES = (
    ('global', 6, 'er-global.svg', global_model),
    ('catalog', None, 'er-catalog.svg', catalog_model),
    ('storage', None, 'er-storage-node.svg', storage_model),
)


def rasterize(svg, png, sharp):
    javascript = (
        "const sharp=require(process.argv[1]); "
        "sharp(process.argv[2],{density:180}).png().toFile(process.argv[3])"
        ".catch(error=>{console.error(error.message);process.exitCode=1});"
    )
    subprocess.run(['node','-e',javascript,sharp,str(svg),str(png)],check=True)


def embed(pptx, output, paths, sharp):
    from lxml import etree
    from pptx import Presentation
    from pptx.opc.constants import RELATIONSHIP_TYPE
    from pptx.opc.package import Part
    from pptx.opc.packuri import PackURI
    from pptx.oxml.ns import qn
    from pptx.util import Inches

    deck = Presentation(pptx)
    with TemporaryDirectory() as temp:
        for page, svg in paths:
            slide = deck.slides[page-1]
            assert 'E-R 图' in slide.shapes[7].text, f'Slide {page} no longer matches this deck'
            # The header, reference, and bottom takeaway are retained.
            for shape in list(slide.shapes)[11:]:
                if shape.top < Inches(5.90):
                    for rel_id in {v for e in shape.element.iter() for k,v in e.attrib.items()
                                   if k == f'{{{OFFICE_REL_NS}}}embed'}:
                        slide.part.drop_rel(rel_id)
                    shape.element.getparent().remove(shape.element)
            preview = Path(temp)/svg.with_suffix('.png').name
            rasterize(svg,preview,sharp)
            w = 12.31
            picture = slide.shapes.add_picture(str(preview), Inches(.51), Inches(1.58),
                                               Inches(w), Inches(w*HEIGHT/WIDTH))
            picture.name = f'E-R vector · {svg.stem}'
            picture._element.nvPicPr.cNvPr.set('descr',ET.parse(svg).getroot().findtext(f'{{{SVG_NS}}}title'))
            package = slide.part.package
            part = Part(PackURI(f'/ppt/media/{svg.name}'),'image/svg+xml',package,svg.read_bytes())
            ref = slide.part.relate_to(part, RELATIONSHIP_TYPE.IMAGE)
            blip = picture._element.blipFill.blip
            ext_list = etree.SubElement(blip, qn('a:extLst'))
            ext = etree.SubElement(ext_list, qn('a:ext'), uri=SVG_EXTENSION)
            svg_blip = etree.SubElement(ext,f'{{{SVG_BLIP_NS}}}svgBlip',nsmap={'asvg':SVG_BLIP_NS})
            svg_blip.set(qn('r:embed'),ref)
        deck.save(output)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path,default=HERE,help='output directory for the SVG sources')
    parser.add_argument('--pptx',type=Path,help='input classroom PPTX')
    parser.add_argument('--output',type=Path,help='output PPTX when embedding the vector figures')
    parser.add_argument('--sharp',default='sharp',help='Node module name or absolute path to sharp')
    args = parser.parse_args()
    if bool(args.pptx) != bool(args.output):
        parser.error('--pptx and --output must be provided together')
    pages = {p.get('id'):p for p in ET.parse(HERE.parent/'database-design.drawio').getroot().findall('diagram')}
    args.directory.mkdir(parents=True,exist_ok=True)
    paths = []
    for key,page,name,build in FIGURES:
        output = args.directory/name
        build(pages[key]).save(output)
        if page is not None:
            paths.append((page,output))
    if args.pptx:
        embed(args.pptx,args.output,paths,args.sharp)


if __name__ == '__main__':
    main()
