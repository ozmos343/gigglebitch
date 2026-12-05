# gigglebitch engine — vendored, renamed

- copied from `~/workspace/glitch-engine/source/` on 2026-12-04. that
  upstream source was the `glitche` engine — the ios app of the same
  lineage that inspired this project, not our product.
- renamed `glitche` -> `gigglebitch` on 2026-12-04, at oz's direction.
  the product is gigglebitch; glitche is the app that inspired it.
  the package is now `gigglebitch/` and every import in this repo
  reads `gigglebitch.*`.
- canonical upstream still lives at `~/workspace/glitch-engine/source/`;
  this copy is what ships to ec2 so the api is self-contained. if the
  engine changes upstream, re-copy and note the date here — and re-apply
  the rename, since upstream still calls itself glitche.
- do not edit this copy in place for api features — api logic lives in
  server.py, one level up.
