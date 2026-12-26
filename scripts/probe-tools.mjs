// Probe whether the configured model supports streaming OpenAI-style tool calls.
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
const headers = { authorization: `Bearer ${cfg.LLM_API_KEY}`, 'content-type': 'application/json' };
const tools = [
  {
    type: 'function',
    function: {
      name: 'inspect_file',
      description: 'Read the first lines of a project file. Call this whenever the user asks about the content of a file.',
      parameters: {
        type: 'object',
        properties: { path: { type: 'string', description: 'Path relative to project root' } },
        required: ['path'],
        additionalProperties: false,
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'report_final',
      description: 'Tell the user the final answer after tool use.',
      parameters: {
        type: 'object',
        properties: { text: { type: 'string' } },
        required: ['text'],
        additionalProperties: false,
      },
    },
  },
];

const variants = [
  { name: 'default-tools', extra: {} },
  { name: 'no-think-tools', extra: { reasoning_effort: 'none' } },
  { name: 'low-think-tools', extra: { reasoning_effort: 'low' } },
];
for (const variant of variants) {
  const t0 = performance.now();
  let content = '';
  let reasoning = '';
  let calls = [];
  let finish = '';
  let error = '';
  let first = 0;
  try {
    const res = await fetch(`${base}/chat/completions`, {
      method: 'POST',
      headers,
      signal: AbortSignal.timeout(60000),
      body: JSON.stringify({
        model: cfg.LLM_MODEL || 'qwen4',
        messages: [
          { role: 'system', content: 'You are Mox, a coding buddy. Use inspect_file to check the README before answering. After tools, report the answer with report_final.' },
          { role: 'user', content: 'What is the title of README.md? Read the file, do not guess.' },
        ],
        tools,
        tool_choice: 'auto',
        stream: true,
        max_tokens: 500,
        temperature: 0.3,
        ...variant.extra,
      }),
    });
    if (!res.ok) {
      error = `HTTP ${res.status}: ${(await res.text()).slice(0, 500)}`;
    } else {
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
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
          if (obj.error) { error += JSON.stringify(obj.error).slice(0, 500); continue; }
          const c = obj.choices?.[0];
          if (!c) continue;
          if (c.finish_reason) finish = c.finish_reason;
          const d = c.delta || {};
          if (d.content) { content += d.content; if (!first) first = performance.now() - t0; }
          if (d.reasoning_content) { reasoning += d.reasoning_content; if (!first) first = performance.now() - t0; }
          for (const tc of d.tool_calls || []) {
            const idx = tc.index ?? 0;
            calls[idx] ||= { id: '', name: '', args: '' };
            if (tc.id) calls[idx].id = tc.id;
            if (tc.function?.name) calls[idx].name += tc.function.name;
            if (tc.function?.arguments) calls[idx].args += tc.function.arguments;
          }
        }
      }
    }
  } catch (e) {
    error = e?.message || String(e);
  }
  console.log(`\n[${variant.name}] first=${Math.round(first)}ms total=${Math.round(performance.now() - t0)}ms finish=${finish || '-'}`);
  console.log('content:', content.slice(0, 500).replace(/\s+/g, ' '));
  console.log('reasoning chars:', reasoning.length, 'head:', reasoning.slice(0, 160).replace(/\s+/g, ' '));
  console.log('tool_calls:', JSON.stringify(calls));
  if (error) console.log('error:', error.replace(/\s+/g, ' ').slice(0, 700));

  if (calls.length && noThrow(calls) && !error) {
    // Feed a real tool result back and verify the model continues correctly.
    const t1 = performance.now();
    let content2 = '';
    let reasoning2 = '';
    let finish2 = '';
    const assistantToolCalls = calls.map((c) => ({
      id: c.id,
      type: 'function',
      function: { name: c.name, arguments: c.args },
    }));
    const messages2 = [
      { role: 'system', content: 'You are Mox, a coding buddy. Use inspect_file to check the README before answering. After tools, report the answer with report_final.' },
      { role: 'user', content: 'What is the title of README.md? Read the file, do not guess.' },
      { role: 'assistant', content: null, tool_calls: assistantToolCalls },
      { role: 'tool', tool_call_id: calls[0].id, content: JSON.stringify({ path: 'README.md', title: 'MOX — Voice Room', first_lines: ['# MOX — Voice Room', '> A third chair at the desk'] }) },
    ];
    let res2;
    try {
      res2 = await fetch(`${base}/chat/completions`, {
        method: 'POST', headers, signal: AbortSignal.timeout(45000),
        body: JSON.stringify({
          model: cfg.LLM_MODEL || 'qwen4', messages: messages2, tools, tool_choice: 'auto',
          stream: true, max_tokens: 300, temperature: 0.3, ...variant.extra,
        }),
      });
      if (!res2.ok) {
        console.log('followup HTTP', res2.status, (await res2.text()).slice(0, 500));
      } else {
        const reader = res2.body.getReader(); const dec = new TextDecoder(); let buf = '';
        let calls2 = [];
        while (true) {
          const { value, done } = await reader.read(); if (done) break;
          buf += dec.decode(value, { stream: true }); let nl;
          while ((nl = buf.indexOf('\n')) >= 0) {
            const line = buf.slice(0, nl).trim(); buf = buf.slice(nl + 1);
            if (!line.startsWith('data:')) continue;
            const data = line.slice(5).trim(); if (data === '[DONE]') continue;
            let obj; try { obj = JSON.parse(data); } catch { continue; }
            const c = obj.choices?.[0]; if (!c) continue;
            if (c.finish_reason) finish2 = c.finish_reason;
            const d = c.delta || {};
            if (d.content) content2 += d.content;
            if (d.reasoning_content) reasoning2 += d.reasoning_content;
            for (const tc of d.tool_calls || []) {
              const idx = tc.index ?? 0; calls2[idx] ||= { id: '', name: '', args: '' };
              if (tc.id) calls2[idx].id = tc.id;
              if (tc.function?.name) calls2[idx].name += tc.function.name;
              if (tc.function?.arguments) calls2[idx].args += tc.function.arguments;
            }
          }
        }
        console.log(`followup total=${Math.round(performance.now() - t1)}ms finish=${finish2 || '-'} content=${content2.slice(0, 300).replace(/\s+/g, ' ')}`);
        console.log('followup reasoning chars:', reasoning2.length, 'head:', reasoning2.slice(0, 200).replace(/\s+/g, ' '));
        console.log('followup calls:', JSON.stringify(calls2));
      }
    } catch (e) { console.log('followup error:', String(e).slice(0, 500)); }
  }
}

function noThrow(calls) {
  try { for (const c of calls) JSON.parse(c.args); return true; } catch { return false; }
}
