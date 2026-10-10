import json
import sys
import tempfile
import wave
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from engine import Engine

with tempfile.TemporaryDirectory(prefix='locallens-audio-') as folder:
    base=Path(folder).resolve();source=base/'source';source.mkdir()
    audio=source/'電子音.wav';samples=(np.sin(np.arange(48000)*2*np.pi*440/16000)*0.2*32767).astype('<i2')
    with wave.open(str(audio),'wb') as f:
        f.setnchannels(1);f.setsampwidth(2);f.setframerate(16000);f.writeframes(samples.tobytes())
    engine=Engine(base/'index',start=False)
    try:
        root=engine.add_root(str(source))['id'];engine.scan(root)
        assert engine.status()['counts'].get('ready')==1,engine.status()
        vector=engine.db.one('SELECT vector,start_seconds,end_seconds FROM segments')
        v=np.frombuffer(vector['vector'],dtype='<f4')
        results=engine.search('電子音が鳴っている',mode='semantic')['items']
        report={'dimension':len(v),'finite':bool(np.isfinite(v).all()),'norm':float(np.linalg.norm(v)),
                'start_seconds':vector['start_seconds'],'end_seconds':vector['end_seconds'],'query_score':results[0]['score']}
        Path(__file__).resolve().parents[1].joinpath('docs/audio-probe.json').write_text(json.dumps(report,indent=2))
        print(json.dumps(report,indent=2))
    finally:engine.close()
