-- One pass over a Rex server: every terminal pane with its title, folder and
-- the status records programs report (OSC 7501), as one JSON line.
local T = "com.superlogical.terminal"
local out = {}

local function method(sid, bid, name, args)
  local ok, r = pcall(rex.call, "block.method",
    { session_id = sid, block_id = bid, method = name, args = args or {} })
  if ok then return r end
  return nil
end

local listed = rex.call("session.list") or {}
for _, s in ipairs(listed.sessions or {}) do
  -- A script sees a session's blocks only after attaching to it.
  pcall(rex.call, "session.attach", { session_id = s.session_id })
  local ok, blocks = pcall(rex.call, "session.list_blocks",
    { session_id = s.session_id })
  for _, b in ipairs((ok and blocks or {}).blocks or {}) do
    if b.creator_name == T then
      local title = method(s.session_id, b.block_id, "title") or {}
      local pwd = method(s.session_id, b.block_id, "pwd") or {}
      local status = method(s.session_id, b.block_id, "program_status") or {}
      table.insert(out, {
        session_id = s.session_id,
        session = s.label,
        block_id = b.block_id,
        window_id = b.window_id,
        label = b.label,
        placement = b.placement,
        title = title.title,
        pwd = pwd.pwd,
        records = status.records or {},
      })
    end
  end
end
print(rex.json.encode({ ran = true, panes = out }))
