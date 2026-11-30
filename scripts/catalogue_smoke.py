#!/usr/bin/env python3
"""Live multi-region tests for the full-catalogue service."""
import argparse
from uuid import uuid4
import json
import math
from pathlib import Path
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import numpy as np
from osgeo import gdal

REGIONS={'new-york':[-74.06,40.60,-73.94,40.75], 'san-francisco':[-122.55,37.74,-122.32,37.88],
         'chesapeake':[-76.50,36.88,-76.20,37.12], 'chicago':[-87.68,41.77,-87.48,41.97],
         'seattle':[-122.48,47.52,-122.28,47.72], 'alaska':[-150.13,61.10,-149.75,61.35],
         'hawaii':[-157.97,21.24,-157.79,21.39], 'guam':[144.59,13.38,144.75,13.53],
         'overview':[-130,22,-60,52]}


class BlankChartError(ValueError):
    pass


def png_rgba(data, size):
    """Decode only PNG, normalizing palette, grey and alpha into comparable RGBA pixels."""
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Expected PNG: '+repr(data[:1800]))
    path = f'/vsimem/enc-preview-{uuid4().hex}.png'
    gdal.FileFromMemBuffer(path, data)
    try:
        with gdal.ExceptionMgr():
            ds = gdal.OpenEx(path, gdal.OF_RASTER, allowed_drivers=['PNG'])
            dimensions = (ds.RasterXSize, ds.RasterYSize)
            if dimensions != size:
                raise ValueError(f'Expected {size} chart, received {dimensions}')
            band = ds.GetRasterBand(1)
            table = band.GetColorTable()
            if table is not None:
                palette = np.array([table.GetColorEntry(i) for i in range(table.GetCount())], dtype=np.uint8)
                return palette[band.ReadAsArray()]
            bands = ds.ReadAsArray().reshape(ds.RasterCount, size[1], size[0])
            if bands.dtype == np.uint16:
                # PNG truecolor uses the high byte. Pillow's 16-bit grayscale
                # conversion saturates intensity at 255.
                bands = (bands.clip(max=255) if ds.RasterCount == 1 else bands >> 8).astype(np.uint8)
            if ds.RasterCount <= 2:
                gray = bands[0]
                bits = int(band.GetMetadataItem('NBITS', 'IMAGE_STRUCTURE') or 8)
                if bits < 8:
                    gray = gray * (255 // (2**bits - 1))
                rgb = (gray, gray, gray)
            else:
                rgb = bands[:3]
            alpha = bands[-1] if ds.RasterCount in (2, 4) else band.GetMaskBand().ReadAsArray()
            return np.dstack((*rgb, alpha))
    finally:
        gdal.Unlink(path)


def check_png(data, size):
    rgba = png_rgba(data, size)
    # Pack RGB into integers so alpha-only variation cannot pass verification.
    rgb = rgba[:, :, :3].astype(np.uint32)
    colors = (rgb[:, :, 0] << 16) | (rgb[:, :, 1] << 8) | rgb[:, :, 2]
    if np.unique(colors).size <= 10:
        raise BlankChartError('Blank chart')


def fetch(url,size):
    begin=time.monotonic()
    with urllib.request.urlopen(url,timeout=180) as response:
        data=response.read();headers=dict(response.headers)
    check_png(data, size)
    return data,headers,round(time.monotonic()-begin,3)


def run(root,out):
    out.mkdir(parents=True,exist_ok=True);results={}
    for region,bbox in REGIONS.items():
        params={'SERVICE':'WMS','REQUEST':'GetMap','VERSION':'1.1.1','LAYERS':'noaa:chart_day','STYLES':'',
            'SRS':'EPSG:4326','BBOX':','.join(map(str,bbox)),'WIDTH':800,'HEIGHT':600,'FORMAT':'image/png'}
        url=root+'/wms?'+urllib.parse.urlencode(params)
        data,headers,seconds=fetch(url,(800,600));(out/(region+'.png')).write_bytes(data)
        results[region]={'bbox':bbox,'wms_seconds':seconds,'png_bytes':len(data)}
        print(region,seconds,'seconds',len(data),'bytes',flush=True)
    for palette in ['day','dusk','night']:
        z=13;cx,cy=-74.01,40.69;n=2**z
        params={'SERVICE':'WMTS','REQUEST':'GetTile','VERSION':'1.0.0','LAYER':'noaa:chart_'+palette,'STYLE':'','FORMAT':'image/png',
            'TILEMATRIXSET':'EPSG:900913','TILEMATRIX':f'EPSG:900913:{z}','TILEROW':int((1-math.asinh(math.tan(math.radians(cy)))/math.pi)/2*n),'TILECOL':int((cx+180)/360*n)}
        url=root+'/gwc/service/wmts?'+urllib.parse.urlencode(params)
        a,first,seconds=fetch(url,(256,256));b,second,_=fetch(url,(256,256));assert a==b
        assert second.get('geowebcache-cache-result')=='HIT',second
        (out/('wmts-'+palette+'.png')).write_bytes(a)
        results['wmts-'+palette]={'url':url,'first_seconds':seconds,'second_result':second.get('geowebcache-cache-result')}
        print('WMTS',palette,'cache HIT',flush=True)
    bbox=REGIONS['new-york']
    p={'SERVICE':'WMS','REQUEST':'GetMap','VERSION':'1.3.0','LAYERS':'noaa:chart_day','CRS':'EPSG:4326',
       'BBOX':','.join(map(str,[bbox[1],bbox[0],bbox[3],bbox[2]])),'WIDTH':800,'HEIGHT':600,'FORMAT':'image/png'}
    # Compare adjacent renders at identical scale. Intervening regional requests
    # can change label placement as the bounded cell pool is reopened.
    reference={**p,'VERSION':'1.1.1','SRS':'EPSG:4326','BBOX':','.join(map(str,bbox))}
    del reference['CRS']
    baseline,_,_=fetch(root+'/wms?'+urllib.parse.urlencode(reference),(800,600))
    data,_,_=fetch(root+'/wms?'+urllib.parse.urlencode(p),(800,600))
    assert np.array_equal(png_rgba(data, (800,600)), png_rgba(baseline, (800,600)))
    results['wms_axis_order_equal']=True
    (out/'results.json').write_text(json.dumps(results,indent=2)+'\n')
    return results


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--url',default='http://127.0.0.1:18080/geoserver');p.add_argument('--out',type=Path,default=Path('evidence/catalogue'))
    a=p.parse_args();run(a.url.rstrip('/'),a.out)
