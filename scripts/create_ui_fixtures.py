"""Tiny, disposable sources for UI verification; original user files are untouched."""
from pathlib import Path
import numpy as np
import wave

root=Path(__file__).resolve().parents[1]/'.test-data/UI-Fixtures'
root.mkdir(parents=True,exist_ok=True)
(root/'nested').mkdir(exist_ok=True)
(root/'nested/海辺の旅.txt').write_text('沖縄の青い海と白い砂浜で夕日を見ました。海辺の旅行の記録です。',encoding='utf-8')
(root/'技術メモ.md').write_text('機械学習のニューラルネットワークとSQLiteデータベースを設計しています。',encoding='utf-8')
content=b'BT /F1 18 Tf 50 760 Td (Marine research: coral reefs in the ocean.) Tj ET'
objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
 b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
 b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',b'<< /Length '+str(len(content)).encode()+b' >>\nstream\n'+content+b'\nendstream']
data=bytearray(b'%PDF-1.4\n');offsets=[0]
for i,obj in enumerate(objects,1):
 offsets.append(len(data));data.extend(str(i).encode()+b' 0 obj\n'+obj+b'\nendobj\n')
xref=len(data);data.extend(b'xref\n0 6\n0000000000 65535 f \n')
for offset in offsets[1:]:data.extend(f'{offset:010d} 00000 n \n'.encode())
data.extend(f'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
(root/'海の研究.pdf').write_bytes(data)
samples=(np.sin(np.arange(48000)*2*np.pi*440/16000)*0.2*32767).astype('<i2')
with wave.open(str(root/'電子音.wav'),'wb') as f:
 f.setnchannels(1);f.setsampwidth(2);f.setframerate(16000);f.writeframes(samples.tobytes())
(root/'整理先').mkdir(exist_ok=True)
print(root)
