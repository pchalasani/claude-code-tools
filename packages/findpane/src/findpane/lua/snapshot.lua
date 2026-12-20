-- One pass over a Rex server: every terminal pane with its title, folder and
-- the status records programs report (OSC 7501), as one JSON line.
-- A failed listing fails the script, so a server that answers badly is never
-- mistaken for one without agents. A pane whose status can't be read is sent
-- with `failed` set to the reason.
local T = "com.superlogical.terminal"
local out = {}

local function method(sid, bid, name)
  local ok, r, err = pcall(rex.call, "block.method",
    { session_id = sid, block_id = bid, method = name, args = {} })
  if not ok then return nil, tostring(r) end
  if r == nil then return nil, tostring(err) end
  return r
end

local listed, err = rex.call("session.list")
if not listed then error("session.list: " .. tostring(err), 0) end
for _, s in ipairs(listed.sessions or {}) do
  -- A script sees a session's blocks only after attaching to it.
  rex.call("session.attach", { session_id = s.session_id })
  local blocks, berr = rex.call("session.list_blocks",
    { session_id = s.session_id })
  if not blocks then
    error("session.list_blocks " .. s.session_id .. ": " .. tostring(berr), 0)
  end
  for _, b in ipairs(blocks.blocks or {}) do
    if b.creator_name == T then
      local status, serr = method(s.session_id, b.block_id, "program_status")
      local title = method(s.session_id, b.block_id, "title") or {}
      local pwd = method(s.session_id, b.block_id, "pwd") or {}
      table.insert(out, {
        session_id = s.session_id,
        session = s.label,
        block_id = b.block_id,
        window_id = b.window_id,
        label = b.label,
        placement = b.placement,
        title = title.title,
        pwd = pwd.pwd,
        records = (status or {}).records or {},
        failed = (not status) and ("program_status: " .. serr) or nil,
      })
    end
  end
end
print(rex.json.encode({ ran = true, panes = out }))
