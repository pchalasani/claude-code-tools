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

local function list_of(value, what)
  -- Rex leaves an empty list out; anything else must be a list.
  if value == nil then return {} end
  if type(value) ~= "table" then error(what .. ": not a list", 0) end
  return value
end

local listed, err = rex.call("session.list")
if type(listed) ~= "table" then error("session.list: " .. tostring(err), 0) end
for _, s in ipairs(list_of(listed.sessions, "session.list")) do
  -- A script sees a session's blocks only after attaching to it.
  rex.call("session.attach", { session_id = s.session_id })
  local blocks, berr = rex.call("session.list_blocks",
    { session_id = s.session_id })
  if type(blocks) ~= "table" then
    error("session.list_blocks " .. s.session_id .. ": " .. tostring(berr), 0)
  end
  for _, b in ipairs(list_of(blocks.blocks, "session.list_blocks")) do
    -- A detached block has no window, so it can't be focused.
    if b.creator_name == T and b.window_id and b.placement ~= "detached" then
      local status, serr = method(s.session_id, b.block_id, "program_status")
      local title, terr = method(s.session_id, b.block_id, "title")
      local pwd, derr = method(s.session_id, b.block_id, "pwd")
      local proc, perr = method(s.session_id, b.block_id, "process")
      table.insert(out, {
        session_id = s.session_id,
        session = s.label,
        block_id = b.block_id,
        window_id = b.window_id,
        label = b.label,
        placement = b.placement,
        title = (title or {}).title,
        pwd = (pwd or {}).pwd,
        foreground_pid = ((proc or {}).foreground or {}).pid,
        records = (status or {}).records or {},
        -- Without the foreground program, a stale record can't be told apart.
        failed = (not status and ("program_status: " .. serr))
          or (not proc and ("process: " .. perr))
          or (not title and ("title: " .. terr))
          or (not pwd and ("pwd: " .. derr)) or nil,
      })
    end
  end
end
print(rex.json.encode({ ran = true, panes = out }))
