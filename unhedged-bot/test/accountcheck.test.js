import { test } from 'node:test';
import assert from 'node:assert/strict';
import { profileFacts, checkAccount, formatAccountCheck } from '../src/accountcheck.js';

const ME_OK = {
  id: 'usr_123abc',
  username: 'pemain1',
  email: 'rahasia@example.com',
  displayName: 'Nama Asli',
  walletAddress: '0x1234567890abcdef1234567890abcdef12345678',
  status: 'active',
  kycStatus: 'none',
  emailVerified: true,
  canWithdraw: true,
  tier: 2,
  createdAt: '2026-11-01T00:00:00Z',
  settings: { withdrawalsEnabled: true, referralCode: 'ABCD1234', country: 'ID' },
  scopes: ['market:read', 'order:place'],
};

test('profileFacts: status ditampilkan, data pribadi hanya nama kolomnya', () => {
  const { shown, hidden } = profileFacts(ME_OK);
  const m = Object.fromEntries(shown.map((f) => [f.path, f.value]));
  assert.equal(m.status, 'active');
  assert.equal(m.kycStatus, 'none');
  assert.equal(m.emailVerified, true);
  assert.equal(m.canWithdraw, true);
  assert.equal(m.tier, 2);
  assert.equal(m['settings.withdrawalsEnabled'], true);
  assert.deepEqual(m.scopes, ['market:read', 'order:place']);
  for (const k of ['id', 'username', 'email', 'displayName', 'walletAddress', 'settings.referralCode', 'settings.country']) {
    assert.ok(hidden.includes(k), `${k} harus disembunyikan`);
    assert.ok(!(k in m), `${k} tidak boleh tampil`);
  }
  const text = JSON.stringify(shown);
  for (const secret of ['rahasia@example.com', 'Nama Asli', 'pemain1', '0x1234567890', 'ABCD1234', 'usr_123abc']) assert.ok(!text.includes(secret), secret);
});

test('profileFacts: nilai string berbentuk email / alamat dompet disembunyikan walau nama kolomnya "status"', () => {
  const { shown, hidden } = profileFacts({ statusNote: 'hubungi admin@x.com', reviewRef: '0xabcdefabcdefabcdefabcdefabcdef12', reason: 'security_review' });
  const m = Object.fromEntries(shown.map((f) => [f.path, f.value]));
  assert.equal(m.reason, 'security_review');
  assert.ok(hidden.includes('statusNote'));
  assert.ok(hidden.includes('reviewRef'));
});

test('checkAccount + formatAccountCheck: hanya GET, perbedaan antar akun ditandai, tanpa data pribadi', async () => {
  const calls = [];
  const fakeApi = (me, bal) => ({
    me: async () => (calls.push('me'), me),
    balance: async () => (calls.push('balance'), bal),
    placeOrder: async () => assert.fail('tidak boleh dipanggil'),
  });
  const blocked = { ...ME_OK, canWithdraw: false, settings: { ...ME_OK.settings, withdrawalsEnabled: false }, createdAt: '2026-11-05T00:00:00Z' };
  const rows = [
    { name: 'Akun1', ...(await checkAccount(fakeApi(blocked, { balance: { available: '300.5', total: '311.38', lockedEngine: '0', lockedBets: '10.88' } }))) },
    { name: 'Akun2', ...(await checkAccount(fakeApi(ME_OK, { balance: { available: '265.46', total: '265.46', lockedEngine: '0', lockedBets: '0' } }))) },
    { name: 'Akun3', error: 'UNHEDGED_API_KEY kosong' },
  ];
  assert.deepEqual(calls, ['me', 'balance', 'me', 'balance']);
  const out = formatAccountCheck(rows);
  assert.match(out, /== Akun1 ==/);
  assert.match(out, /canWithdraw: false/);
  assert.match(out, /BEDA ANTAR AKUN/);
  assert.match(out, /canWithdraw: Akun1=false · Akun2=true/);
  assert.match(out, /settings\.withdrawalsEnabled: Akun1=false · Akun2=true/);
  assert.doesNotMatch(out, /createdAt: Akun1/); // tanggal dibuat wajar beda, bukan petunjuk
  assert.match(out, /balance\.available=300\.5/);
  assert.match(out, /UNHEDGED_API_KEY kosong/);
  assert.match(out, /Ada kolom izin\/status penarikan/);
  for (const secret of ['rahasia@example.com', 'Nama Asli', 'pemain1', '0x1234567890', 'ABCD1234', 'usr_123abc']) assert.ok(!out.includes(secret), secret);
});

test('formatAccountCheck: tanpa kolom penarikan → arahkan ke support; error API ditampilkan', async () => {
  const err = Object.assign(new Error('GET /api/v1/users/me -> HTTP 403: forbidden account restricted'), { status: 403 });
  const rows = [
    { name: 'Akun1', ...(await checkAccount({ me: async () => ({ id: 'x', username: 'u', status: 'active' }), balance: async () => ({ balance: { available: 1, total: 1 } }) })) },
    { name: 'Akun2', ...(await checkAccount({ me: async () => { throw err; }, balance: async () => ({ balance: { available: 2, total: 2 } }) })) },
  ];
  const out = formatAccountCheck(rows);
  assert.match(out, /Profil \(\/users\/me\): GAGAL dibaca — GET \/api\/v1\/users\/me -> HTTP 403: forbidden account restricted/);
  assert.match(out, /API tidak memberi tanda izin\/blokir penarikan/);
  assert.match(out, /hanya bisa dari support/);
});

test('formatAccountCheck: angka penarikan di saldo bukan tanda blokir; riwayat & yang tertahan diringkas', async () => {
  const bal = (withdrawn, held) => ({
    balance: { available: '100', lockedWithdraws: held, totalWithdrawn: withdrawn, total: '100' },
    withdrawalFee: 2.5,
    withdrawalMinAmount: 1,
  });
  const me = { id: 'x', username: 'u', role: 'USER', emailVerified: true };
  const rows = [
    { name: 'Akun1', ...(await checkAccount({ me: async () => me, balance: async () => bal('59.0481910000', '0.0000000000') })) },
    { name: 'Akun2', ...(await checkAccount({ me: async () => me, balance: async () => bal('41.95', '5') })) },
  ];
  const out = formatAccountCheck(rows);
  assert.match(out, /Akun1 ==[\s\S]*Penarikan: pernah berhasil ditarik \$59\.05 · tidak ada yang tertahan/);
  assert.match(out, /Akun2 ==[\s\S]*Penarikan: pernah berhasil ditarik \$41\.95 · SEDANG TERTAHAN\/DIPROSES \$5\.00/);
  assert.match(out, /Kolom status sama di semua akun/);
  assert.match(out, /API tidak memberi tanda izin\/blokir penarikan/);
  assert.doesNotMatch(out, /Ada kolom izin/);
});
