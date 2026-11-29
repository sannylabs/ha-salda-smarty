import sys, zipfile, re, xml.etree.ElementTree as ET
NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
      'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
z = zipfile.ZipFile(sys.argv[1])
ss = []
if 'xl/sharedStrings.xml' in z.namelist():
    for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si', NS):
        ss.append(''.join(t.text or '' for t in si.iter('{%s}t' % NS['m'])))
wb = ET.fromstring(z.read('xl/workbook.xml'))
rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
relmap = {r.get('Id'): r.get('Target') for r in rels}
def col(ref):
    s = re.match(r'[A-Z]+', ref).group(); n = 0
    for c in s: n = n*26 + ord(c)-64
    return n-1
for sh in wb.find('m:sheets', NS):
    rid = sh.get('{%s}id' % NS['r'])
    path = 'xl/' + relmap[rid].lstrip('/').replace('xl/', '')
    print('=' * 20, sh.get('name'), path)
    root = ET.fromstring(z.read(path))
    for row in root.iter('{%s}row' % NS['m']):
        cells = {}
        for c in row.findall('m:c', NS):
            v = c.find('m:v', NS); t = c.get('t')
            if t == 'inlineStr':
                val = ''.join(x.text or '' for x in c.iter('{%s}t' % NS['m']))
            elif v is None: continue
            elif t == 's': val = ss[int(v.text)]
            else: val = v.text
            cells[col(c.get('r'))] = val.replace('\n', ' / ')
        if cells:
            mx = max(cells)
            print(row.get('r'), ' | '.join(cells.get(i, '') for i in range(mx+1)))
