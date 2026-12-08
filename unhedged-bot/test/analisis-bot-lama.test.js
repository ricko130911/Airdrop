// Alat analisis log bot lama: menggabungkan SIGNAL -> FILL -> WON/LOST per akun.
import test from 'node:test';
import assert from 'node:assert/strict';
import { parseLog, report } from '../tools/analisis-bot-lama.mjs';

const LOG = `2026-12-08T00:19:01.212Z [INFO] SIGNAL CC 5 Min BUY Down p=0.916 ask=0.88 edge=0.031 left=58.8s accts=1(LIVE),2(LIVE)
2026-12-08T00:19:01.314Z [INFO] LIVE FILL acct2 CC 5 Min Down 2.24@0.880 cost=$1.98 fee=$0.012
2026-12-08T00:19:01.348Z [INFO] LIVE FILL acct1 CC 5 Min Down 2.24@0.880 cost=$1.98 fee=$0.012
2026-12-08T00:20:10.029Z [INFO] tracking CC 5 Min cmx end=2026-12-08T00:25:00.000Z
2026-12-08T00:20:19.767Z [INFO] LIVE WON acct2 CC 5 Min Down pnl=+$0.26
2026-12-08T00:20:19.767Z [INFO] LIVE WON acct1 CC 5 Min Down pnl=+$0.26
2026-12-08T00:24:30.000Z [INFO] SIGNAL BTC 15 Min BUY Up p=0.93 ask=0.91 edge=0.02 left=25.0s accts=1(LIVE)
2026-12-08T00:24:30.100Z [INFO] LIVE FILL acct1 BTC 15 Min Up 2.18@0.910 cost=$1.98 fee=$0.008
2026-12-08T00:25:10.000Z [INFO] LIVE LOST acct1 BTC 15 Min Up pnl=-$1.98`.split('\n');

test('analisis bot lama: transaksi, menang/kalah, kelompok harga & sisa waktu', () => {
  const t = parseLog(LOG);
  assert.equal(t.length, 3);
  assert.deepEqual(t.map((x) => [x.acct, x.asset, x.won, x.pnl, x.left]), [
    [2, 'CC', true, 0.26, 58.8],
    [1, 'CC', true, 0.26, 58.8],
    [1, 'BTC', false, -1.98, 25],
  ]);
  const txt = report(t, Date.parse('2026-12-08T01:00:00Z'));
  assert.match(txt, /3 transaksi selesai dari 2 akun/);
  assert.match(txt, /Total: menang 66\.7% vs impas 89\.0% · -\$1\.46/);
  assert.match(txt, /0\.85-0\.90\s+2\s+100\.0%/);
  assert.match(txt, /0\.90-0\.93\s+1\s+0\.0%/);
  assert.match(txt, /45-60\s+2/);
  assert.match(txt, /KHUSUS di bawah 60 dtk: 3 transaksi/);
});
