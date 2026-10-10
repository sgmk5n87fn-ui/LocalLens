"""Real, offline inference in a separate process for each precision variant."""
import argparse
import json
import resource
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import mlx.core as mx
import numpy as np
from PIL import Image, ImageOps
from embedding import GemmaMLX, model_cache_path

parser = argparse.ArgumentParser()
parser.add_argument('--variant', choices=['4bit', 'bf16'], required=True)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
db_path = Path.home() / 'Library/Application Support/LocalLens/index.sqlite3'
with sqlite3.connect(f'file:{db_path}?mode=ro', uri=True) as db:
    image_path = next(Path(x[0]) for x in db.execute("SELECT path FROM files WHERE status='ready' AND kind='image' ORDER BY path") if Path(x[0]).is_file())
    video_path = next(Path(x[0]) for x in db.execute("SELECT f.path FROM files f JOIN contents c ON c.hash=f.content_hash WHERE f.status='ready' AND f.kind='video' AND c.duration BETWEEN 0.1 AND 10 ORDER BY f.size") if Path(x[0]).is_file())

report = {'variant': args.variant, 'timings': {}, 'vectors': {}, 'inputs': {'image': str(image_path), 'video': str(video_path)}}
backend = GemmaMLX(args.variant)
report['model'] = backend.signature
weights = model_cache_path(args.variant) / 'model.safetensors'
report['weight_bytes'] = weights.stat().st_size
with weights.open('rb') as stream:
    tensors = json.loads(stream.read(int.from_bytes(stream.read(8), 'little')))
report['weight_dtypes'] = sorted({x['dtype'] for name,x in tensors.items() if name != '__metadata__'})
if args.variant == 'bf16':
    assert report['weight_dtypes'] == ['BF16']
mx.reset_peak_memory()
start = time.monotonic(); backend.load(); report['timings']['load'] = time.monotonic()-start

def record(name, operation):
    start = time.monotonic(); vector = operation()
    assert vector.shape == (768,) and np.isfinite(vector).all()
    assert abs(float(np.linalg.norm(vector))-1) < 1e-5
    report['timings'][name] = time.monotonic()-start
    report['vectors'][name] = vector.tolist()
    return vector

query = record('query', lambda: backend.text('赤い惑星は何ですか', query=True))
mars = record('mars', lambda: backend.text('火星は赤い惑星として知られています。'))
venus = record('venus', lambda: backend.text('金星は地球に似た惑星です。'))
report['mars_venus'] = [float(query @ mars), float(query @ venus)]
assert report['mars_venus'][0] > report['mars_venus'][1]
with Image.open(image_path) as source:
    image = ImageOps.exif_transpose(source).convert('RGB'); image.thumbnail((2048,2048))
    record('image', lambda: backend.image(image))
import cv2
capture = cv2.VideoCapture(str(video_path))
try:
    duration = capture.get(cv2.CAP_PROP_FRAME_COUNT)/capture.get(cv2.CAP_PROP_FPS)
    frames = []
    for seconds in np.linspace(0,duration*0.8,4):
        capture.set(cv2.CAP_PROP_POS_MSEC,float(seconds)*1000)
        ok,frame = capture.read(); assert ok
        frame = Image.fromarray(cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)); frame.thumbnail((1024,1024)); frames.append(frame)
    record('video', lambda: backend.video(frames))
finally:
    capture.release()
wave = (0.1*np.sin(2*np.pi*440*np.arange(3*16000)/16000)).astype(np.float32)
record('audio', lambda: backend.audio(wave))
report['mlx_peak_bytes'] = mx.get_peak_memory()
report['rss_peak_bytes'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps({key:value for key,value in report.items() if key not in {'vectors','inputs'}},ensure_ascii=False,indent=2))
