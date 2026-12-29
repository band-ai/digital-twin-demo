// Chat UI. Posts to ui-backend which talks Band REST + WS directly.
//
// contextId is held in memory only — it persists across turns within a
// single page load (so multiple messages reuse the same Band room) but
// resets on every refresh, so a refresh starts a fresh session. The
// "New session" button does the same thing without requiring a refresh.
//
// Welcome panel (the suggestion-card empty state) is visible while the
// transcript is empty and hidden the moment a message lands. Resetting
// the session brings it back.

const $ = (sel) => document.querySelector(sel);
const transcript = $('#transcript');
const compose = $('#compose');
const textEl = $('#text');
const sendBtn = $('#send');
const welcome = $('#welcome');

let _contextId = null;

function getContextId() {
  if (!_contextId) {
    _contextId = crypto.randomUUID();
  }
  return _contextId;
}

function hideWelcome() {
  welcome?.classList.add('hidden');
}

function showWelcome() {
  welcome?.classList.remove('hidden');
}

function resetSession() {
  _contextId = null;
  transcript.innerHTML = '';
  showWelcome();
  textEl.focus();
}

function appendMessage(who, content, extraCls = '') {
  hideWelcome();
  const li = document.createElement('li');
  if (extraCls) li.classList.add(extraCls);
  const body = document.createElement('div');
  body.className = 'bubble-body';
  const w = document.createElement('div');
  w.className = 'who';
  w.textContent = who;
  const c = document.createElement('div');
  c.className = 'content';
  // Links show as "label (url)": the sample deck URL goes nowhere.
  content.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '$1 ($2)').split('\n').forEach((line, i) => {
    if (i) c.append('\n');
    const heading = /^#{1,6}\s+(.*)$/.exec(line);
    const target = heading ? c.appendChild(document.createElement('span')) : c;
    if (heading) target.className = 'heading';
    (heading ? heading[1] : line).split(/\*\*(.+?)\*\*/).forEach((part, j) => {
      if (j % 2) target.appendChild(document.createElement('strong')).textContent = part;
      else target.append(part);
    });
  });
  body.appendChild(w);
  body.appendChild(c);
  li.appendChild(body);
  transcript.appendChild(li);
  transcript.scrollTop = transcript.scrollHeight;
}

function showThinking() {
  hideThinking();  // never have two
  hideWelcome();
  const li = document.createElement('li');
  li.id = 'thinking';
  li.className = 'thinking';
  const dots = document.createElement('div');
  dots.className = 'thinking-dots';
  for (let i = 0; i < 3; i++) {
    dots.appendChild(document.createElement('span'));
  }
  li.appendChild(dots);
  transcript.appendChild(li);
  transcript.scrollTop = transcript.scrollHeight;
}

function hideThinking() {
  const el = document.getElementById('thinking');
  if (el) el.remove();
}

async function send(text) {
  const contextId = getContextId();
  appendMessage('you', text, 'me');
  showThinking();
  sendBtn.disabled = true;

  try {
    const res = await fetch('/chat', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ text, contextId }),
    });
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let sep;
      while ((sep = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, sep);
        buffer = buffer.slice(sep + 2);
        let event = 'message';
        const dataLines = [];
        for (const line of frame.split('\n')) {
          if (line.startsWith('event: ')) event = line.slice(7);
          else if (line.startsWith('data: ')) dataLines.push(line.slice(6));
        }
        if (!dataLines.length) continue;
        const payload = JSON.parse(dataLines.join('\n'));
        handle(event, payload);
      }
    }
  } catch (err) {
    appendMessage('error', String(err?.message || err));
  } finally {
    hideThinking();
    sendBtn.disabled = false;
    autoResizeComposer();
  }
}

function handle(event, data) {
  if (event === 'message') {
    hideThinking();
    appendMessage(data.from || 'agent', data.content || '');
  } else if (event === 'room') {
    window.__currentContextId = data.contextId;
    window.__currentRoomId = data.roomId;
  } else if (event === 'error') {
    hideThinking();
    appendMessage('error', data.message || 'unknown error');
  }
}

// Auto-grow the composer textarea up to its max-height (200px in CSS),
// then let it scroll. Called on input and after every send.
function autoResizeComposer() {
  textEl.style.height = 'auto';
  textEl.style.height = Math.min(textEl.scrollHeight, 200) + 'px';
}

textEl.addEventListener('input', autoResizeComposer);

// Enter sends, Shift+Enter inserts a newline (standard chat-input affordance).
textEl.addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter' && !ev.shiftKey) {
    ev.preventDefault();
    compose.requestSubmit();
  }
});

compose.addEventListener('submit', (ev) => {
  ev.preventDefault();
  const text = textEl.value.trim();
  if (!text) return;
  textEl.value = '';
  autoResizeComposer();
  send(text);
});

$('#reset-btn').addEventListener('click', resetSession);

// Suggestion cards in the welcome panel: clicking sends the prompt
// directly (gateway-style — the user gets straight into the conversation).
document.querySelectorAll('.suggestion-card').forEach((card) => {
  card.addEventListener('click', () => {
    const prompt = card.dataset.prompt;
    if (!prompt) return;
    send(prompt);
  });
});
