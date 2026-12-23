import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from antenna import normalize, digest

a = "<html><script>var t=Date.now()</script><body>本文 <!-- c --> カウンタ 123</body></html>"
b = "<html><script>var t=999</script><body>本文   カウンタ 456</body></html>"
c = "<html><body>本文が変わった カウンタ 456</body></html>"
ig = [r"カウンタ \d+"]
assert digest(normalize(a, ig)) == digest(normalize(b, ig)), "volatile parts must not count"
assert digest(normalize(b, ig)) != digest(normalize(c, ig)), "real change must count"
print("ok: script/comment/counter ignored, body change detected")
