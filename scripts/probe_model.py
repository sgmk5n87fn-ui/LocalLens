"""Run on this Mac; no network and no source modifications."""
import json
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import numpy as np
from PIL import Image
from embedding import GemmaMLX

backend = GemmaMLX()
t = time.monotonic()
query = backend.text('赤い惑星は何ですか', query=True)
texts = [backend.text('火星は赤い惑星として知られています。'), backend.text('金星は地球に似た惑星です。')]
with Image.open(next((Path.home() / 'Desktop/Embedding3').glob('*.png'))) as image:
    vector = backend.image(image.convert('RGB'))
report = {'model': backend.signature, 'dimension': len(query), 'finite': bool(np.isfinite(vector).all()),
          'image_norm': float(np.linalg.norm(vector)), 'mars_venus': [float(query @ x) for x in texts],
          'image_text_cosine': float(query @ vector), 'seconds': time.monotonic() - t}
assert report['dimension'] == 768 and report['finite'] and report['mars_venus'][0] > report['mars_venus'][1]
print(json.dumps(report, ensure_ascii=False, indent=2))
