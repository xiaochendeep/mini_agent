// Real HTTP + PVC persistence smoke test. Creates and removes only its own test records.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
const lanes = [
  ['codex', 8781, 'mini-agent'],
  ['antigravity', 8782, 'mini-agent'],
  ['hermes', 8783, 'mini-agent'],
  ['main', 8784, 'mini-agent'],
  ['deepseekharness', 8785, 'mini-agent'],
  ['cursor', 8786, 'mini-agent'],
];
const records = [];
async function request(port, path, method = 'GET', body, attempt = 0) {
  try {
  const res = await fetch(`http://127.0.0.1:${port}${path}`, {
    method, headers: {'Content-Type': 'application/json', Connection: 'close'},
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(15000),
  });
  assert(res.ok, `${port} ${method} ${path}: HTTP ${res.status}`);
  return await res.json();
  } catch (error) {
    // Node Ready can precede the NodePort/Colima forwarding update by a moment.
    if (method !== 'GET' || attempt >= 20) throw error;
    await new Promise(resolve => setTimeout(resolve, 1000));
    return request(port, path, method, body, attempt + 1);
  }
}
try {
  for (const [name, port, ns] of lanes) {
    const page = await fetch(`http://127.0.0.1:${port}/`, {headers: {Connection: 'close'}});
    assert(page.ok && (await page.text()).includes('<html'), `${name}: UI not ready`);
    await request(port, '/api/plugins');
    const session = await request(port, '/api/sessions', 'POST', {title: `k8s-smoke-${Date.now()}-${name}`});
    const record = {port, session: session.session_id};
    records.push(record);
    const memory = await request(port, '/api/memory/long-term', 'POST', {content: `k8s-smoke-${session.session_id}`});
    record.memory = memory.id;
    assert(record.memory, 'Missing memory ID');
    for (const [, otherPort] of lanes) {
      if (otherPort === port) continue;
      const otherSessions = await request(otherPort, '/api/sessions');
      assert(!otherSessions.some(s => s.session_id === session.session_id), 'Session leaked between lanes');
      const otherMemory = await request(otherPort, '/api/memory/long-term');
      assert(!otherMemory.some(m => m.id === memory.id), 'Memory leaked between lanes');
    }
    execFileSync('kubectl', ['--context', 'kind-mini-agent', '-n', ns, 'rollout', 'restart', `deployment/${name}`], {stdio: 'inherit'});
    execFileSync('kubectl', ['--context', 'kind-mini-agent', '-n', ns, 'rollout', 'status', `deployment/${name}`, '--timeout=180s'], {stdio: 'inherit'});
    const restored = await request(port, `/api/sessions/${session.session_id}`);
    assert.equal(restored.title, session.title);
    assert((await request(port, '/api/memory/long-term')).some(m => m.id === memory.id), 'Memory lost on restart');
    console.log(`${name}: UI, API, isolation, session + memory persistence PASS`);
  }
} finally {
  for (const {port, session, memory} of records) {
    if (session) await request(port, `/api/sessions/${session}`, 'DELETE');
    if (memory) await request(port, `/api/memory/long-term/${memory}`, 'DELETE');
  }
}
