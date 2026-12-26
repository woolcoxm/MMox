// Development probe for the local OpenAI-compatible model endpoint.
// Reads credentials from .env.local and never prints them.
import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';

const root = path.resolve(import.meta.dirname, '..');
const cfg = {};
for (const line of fs.readFileSync(path.join(root, '.env.local'), 'utf8').split(/\r?\n/)) {
  const m = line.match(/^([^#=]+)=(.*)$/);
  if (m) cfg[m[1].trim()] = m[2].trim();
}

const base = cfg.LLM_BASE_URL.replace(/\/$/, '');
const headers = {
  authorization: `Bearer ${cfg.LLM_API_KEY}`,
  'content-type': 'application/json',
};
const model = cfg.LLM_MODEL || 'qwen4';

const cases = [
  { name: 'default', extra: {} },
  { name: 'no-think/template', extra: { chat_template_kwargs: { enable_thinking: false } } },
  { name: 'no-think/top-level', extra: { enable_thinking: false } },
  { name: 'no-think/effort', extra: { reasoning_effort: 'none' } },
];

for (const c of cases) {
  const t0 = performance.now();
  let firstContentAt = 0;
  let firstAnyAt = 0;
  let reasoning = '';
  let content = '';
  let done = '';
  let error = '';
  try {
    const res = await fetch(`${base}/chat/completions`, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        model,
        messages: [
          { role: 'system', content: 'You are Mox, a concise, warm, witty coding buddy. Reply in one or two short spoken sentences.' },
          { role: 'user', content: 'I just fixed a nasty bug. Ask me one curious follow-up question.' },
        ],
        max_tokens: 180,
        temperature: 0.6,
        stream: true,
        ...c.extra,
      }),
      signal: AbortSignal.timeout(45000),
    });
    if (!res.ok) {
      error = `HTTP ${res.status}: ${(await res.text()).slice(0, 400)}`;
    } else {
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      while (true) {
        const { value, done: streamDone } = await reader.read();
        if (streamDone) break;
        buf += dec.decode(value, { stream: true });
        let nl;
        while ((nl = buf.indexOf('\n')) >= 0) {
          const line = buf.slice(0, nl).trim();
          buf = buf.slice(nl + 1);
          if (!line.startsWith('data:')) continue;
          const data = line.slice(5).trim();
          if (data === '[DONE]') continue;
          let obj;
          try { obj = JSON.parse(data); } catch { continue; }
          const d = obj.choices?.[0]?.delta || {};
          const now = performance.now() - t0;
          if (d.reasoning_content) {
            reasoning += d.reasoning_content;
            if (!firstAnyAt) firstAnyAt = now;
          }
          if (d.content) {
            content += d.content;
            if (!firstContentAt) firstContentAt = now;
          }
          if (obj.choices?.[0]?.finish_reason) done = obj.choices[0].finish_reason;
          if (obj.error) error += String(obj.error);
        }
      }
    }
  } catch (e) {
    error = e?.message || String(e);
  }
  const total = Math.round(performance.now() - t0);
  console.log(`\n[${c.name}] firstAny=${Math.round(firstAnyAt)}ms firstContent=${Math.round(firstContentAt)}ms total=${total}ms finish=${done || '-'}`);
  console.log(`reasoning(${reasoning.length}): ${reasoning.slice(0, 160).replace(/\s+/g, ' ')}`);
  console.log(`content(${content.length}): ${content.slice(0, 320).replace(/\s+/g, ' ')}`);
  if (error) console.log(`error: ${error.replace(/\s+/g, ' ').slice(0, 500)}`);
}

