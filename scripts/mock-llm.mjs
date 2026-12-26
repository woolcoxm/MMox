// Tiny OpenAI-compatible streaming stub for deterministic UI / pipeline tests.
// It is intentionally NOT used by the production app.
import http from 'node:http';

const port = Number(process.env.MOCK_LLM_PORT || 8091);
const host = '127.0.0.1';
const reply = "Nice. Keep your functions small and give them names that say what they do. Want to try one together?";

function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(body) });
  res.end(body);
}

const server = http.createServer((req, res) => {
  if (req.method === 'GET' && req.url === '/v1/models') {
    return sendJson(res, 200, {
      object: 'list',
      data: [{ id: 'mock-buddy', object: 'model', created: 0, owned_by: 'test' }],
    });
  }
  if (req.method === 'GET' && req.url === '/health') {
    return sendJson(res, 200, { status: 'ok', model: 'mock-buddy' });
  }
  if (req.method !== 'POST' || req.url !== '/v1/chat/completions') {
    return sendJson(res, 404, { error: { message: 'not found' } });
  }
  let raw = '';
  req.setEncoding('utf8');
  req.on('data', (c) => (raw += c));
  req.on('end', () => {
    let body = {};
    try { body = JSON.parse(raw); } catch {}
    const wantsStream = body.stream === true;
    const model = body.model || 'mock-buddy';
    if (!wantsStream) {
      return sendJson(res, 200, {
        id: 'chatcmpl-mock',
        object: 'chat.completion',
        created: Math.floor(Date.now() / 1000),
        model,
        choices: [{ index: 0, message: { role: 'assistant', content: reply }, finish_reason: 'stop' }],
        usage: { prompt_tokens: 32, completion_tokens: 18, total_tokens: 50 },
      });
    }
    res.writeHead(200, {
      'content-type': 'text/event-stream',
      'cache-control': 'no-cache',
      connection: 'keep-alive',
    });
    const send = (obj) => res.write(`data: ${JSON.stringify(obj)}\n\n`);
    const base = { id: 'chatcmpl-mock', object: 'chat.completion.chunk', created: Math.floor(Date.now() / 1000), model };
    let closed = false;
    let timer = null;
    // IncomingMessage 'close' fires after the request body finishes on modern
    // Node; only the response closing early means the client went away.
    res.on('close', () => {
      closed = true;
      if (timer) clearInterval(timer);
    });
    setTimeout(() => {
      if (closed) return;
      send({ ...base, choices: [{ index: 0, delta: { role: 'assistant' }, finish_reason: null }] });
      const tokens = reply.match(/\S+\s*/g) || [reply];
      let i = 0;
      timer = setInterval(() => {
        if (closed) return clearInterval(timer);
        if (i < tokens.length) {
          send({ ...base, choices: [{ index: 0, delta: { content: tokens[i++] }, finish_reason: null }] });
          return;
        }
        clearInterval(timer);
        send({ ...base, choices: [{ index: 0, delta: {}, finish_reason: 'stop' }], usage: { prompt_tokens: 32, completion_tokens: 18, total_tokens: 50 } });
        res.write('data: [DONE]\n\n');
        res.end();
      }, 28);
    }, 260);
  });
});

server.listen(port, host, () => console.log(`mock-llm listening on http://${host}:${port}/v1`));
