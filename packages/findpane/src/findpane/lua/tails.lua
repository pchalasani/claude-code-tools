-- The last LINES lines of each requested pane, as one JSON line.
-- Prepended by findpane: local WANT = { {session_id=..., block_id=...}, ... }
-- and local LINES = <number>.
local function last_lines(text, n)
  local pos, seen = #text, 0
  -- Walk back from the end; a scrollback can hold 100,000 lines.
  while pos > 0 do
    if text:byte(pos) == 10 then
      seen = seen + 1
      if seen >= n then return text:sub(pos + 1) end
    end
    pos = pos - 1
  end
  return text
end

local out = {}
for _, w in ipairs(WANT) do
  pcall(rex.call, "session.attach", { session_id = w.session_id })
  local ok, r = pcall(rex.call, "block.method", {
    session_id = w.session_id, block_id = w.block_id, method = "format",
    args = { format = "text", trim = true, unwrap = true },
  })
  if ok and r and r.content then
    out[w.block_id] = last_lines(r.content, LINES)
  end
end
print(rex.json.encode({ ran = true, tails = out }))
