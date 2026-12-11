import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

// Exercise the rendered composer's listeners and WebSocket frames without a browser service.
const input = Object.assign(new EventTarget(), { style: {}, value: "" });
const elements = new Map([
  ["composer-input", input], ["composer-send", new EventTarget()],
  ["chat-scroll", {}], ["status-line", {}],
]);
const sent = [];
let socket;
class WebSocket {
  static OPEN = 1;
  readyState = WebSocket.OPEN;
  constructor() { socket = this; }
  send(frame) { sent.push(JSON.parse(frame)); }
}
runInNewContext(readFileSync(0, "utf8"), {
  Event, WebSocket, window: new EventTarget(), location: new URL("https://chat.example/"),
  document: {
    querySelector: () => ({getAttribute: () => "webui:default"}),
    getElementById: id => elements.get(id),
  },
});
socket.onmessage({ data: JSON.stringify({event: "ready"}) });
input.value = "你好";
function enter(properties = {}) {
  const key = Object.assign(new Event("keydown", {cancelable: true}), {key: "Enter"}, properties);
  input.dispatchEvent(key);
  return key.defaultPrevented;
}

input.dispatchEvent(new Event("compositionstart"));
assert.equal(enter(), false);
input.dispatchEvent(new Event("compositionend"));
assert.equal(enter({isComposing: true}), false);
assert.equal(enter({keyCode: 229}), false);
assert.equal(enter({shiftKey: true}), false);
assert.equal(sent.length, 0);
assert.equal(input.value, "你好");
assert.equal(enter(), true);
assert.deepEqual(sent.map(frame => frame.text), ["你好"]);
