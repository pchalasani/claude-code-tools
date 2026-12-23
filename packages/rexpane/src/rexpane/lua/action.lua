-- rexpane for Rex: press a key, say what you need to do, and jump to the
-- agent pane that is already working on it.
--
-- Written by `rexpane lua --install`. Load it from ~/.config/rex/init.lua with
--   require("rexpane")
-- then run `rex config reload`.

-- The rexpane command. To keep the cards on another machine, run it there:
--   local REXPANE = { "ssh", "moby", "rexpane" }
local REXPANE = { "@REXPANE@" }
-- Paste the task into the chosen pane (without pressing Return).
local TYPE_TASK = @TYPE_TASK@
local KEY = "@KEY@"
-- True when REXPANE runs through ssh, whose remote shell reads the arguments.
local QUOTE = @QUOTE@

local function shell_quote(s)
  return "'" .. s:gsub("'", "'\\''") .. "'"
end

local function rexpane(args)
  local argv = {}
  for _, a in ipairs(REXPANE) do argv[#argv + 1] = a end
  for _, a in ipairs(args) do
    argv[#argv + 1] = QUOTE and shell_quote(a) or a
  end
  -- Rex gives an action 30 seconds; stay inside them.
  local r, err = rex.exec(argv, { timeout = 25 })
  if not r then return nil, err end
  local ok, data = pcall(rex.json.decode, r.stdout or "")
  if not (ok and type(data) == "table" and data.ran == true) then data = nil end
  if r.ok and data then return data end
  if data and data.error then return nil, data.error end
  local why = (r.stderr ~= "" and r.stderr) or r.stdout or ""
  return nil, "rexpane failed: " .. why:sub(1, 300)
end

-- A prompt with no answer: fine if the person backed out, an error otherwise.
local function quiet(why, detail)
  if why == "cancelled" or why == "timeout" then return end
  error("rexpane: the palette couldn't ask (" .. tostring(why) .. ") "
    .. tostring(detail or ""), 0)
end

-- Asks this machine's own Rex server, through its CLI: while a session of
-- another host is in front, rex.call goes to that host instead.
local LOCAL = [[
unset REX_SERVER REX_SESSION REX_BLOCK REX_CLIENT
PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
app="$HOME/Library/Application Support/com.superlogical.rex/RexServer"
PATH="$PATH:$app/Versions/Current/Rex Server.app/Contents/MacOS"
exec rex --autostart=false do -e '
local c, cerr = rex.call("client.list", {})
if not c then error(cerr, 0) end
local s, serr = rex.call("session.list", {})
if not s then error(serr, 0) end
print(rex.json.encode({ clients = c.clients, sessions = s.sessions }))'
]]

-- The name of the app that ran the action, if the session is on another
-- machine; nil if it is on this one. Rex's session.select only finds sessions
-- of this machine, so the session's own host has to switch the app.
local function app_for(client_id, session_id)
  local r, err = rex.exec({ "/bin/sh", "-c", LOCAL }, { timeout = 8 })
  if not (r and r.ok) then
    error("rexpane: couldn't ask this machine's Rex: "
      .. tostring(err or r.stderr):sub(1, 300), 0)
  end
  local here = rex.json.decode(r.stdout)
  for _, s in ipairs(here.sessions or {}) do
    if s.session_id == session_id then return nil end
  end
  -- An app has several connections; only one of them carries its name.
  local pid
  for _, c in ipairs(here.clients or {}) do
    if c.client_id == client_id then pid = (c.principal or {}).pid end
  end
  for _, c in ipairs(here.clients or {}) do
    local info = c.info or {}
    if info.kind == "app" and info.label
        and (c.client_id == client_id
             or (pid and (c.principal or {}).pid == pid)) then
      return info.label
    end
  end
  error("rexpane: can't tell which Rex app this is", 0)
end

rex.action{
  name = "rexpane",
  title = "Find Pane…",
  run = function(ctx)
    local task, why, detail = rex.ui.input{
      title = "What do you need to do?",
      placeholder = "e.g. the release notes for the new parser",
    }
    if not task then return quiet(why, detail) end
    if task:match("^%s*$") then return end

    -- "--" so a task that starts with a dash isn't read as an option. A
    -- slow model gives way to the words ranker after 15 seconds.
    local res, err = rexpane({ "rank", "--json", "--deadline", "15", "--", task })
    if not res then error(err, 0) end

    local items = {}
    for _, m in ipairs(res.matches or {}) do
      items[#items + 1] = {
        id = m.id,
        title = m.name,
        subtitle = m.blurb,
        detail = string.format("%s · %d%%", m.host, math.floor(m.score * 100 + 0.5)),
        icon = "terminal",
      }
    end
    local new = {
      id = "@new",
      title = "Start a new session",
      subtitle = res.confident and "" or "No pane looks like a good fit",
      icon = "plus",
    }
    if res.confident then
      items[#items + 1] = new
    else
      table.insert(items, 1, new)
    end

    -- Say so when the configured ranker failed and shared words stood in.
    local title = res.error and ("Jump to (" .. res.error:sub(1, 80) .. ")")
      or "Jump to"
    local choice, pwhy, pdetail = rex.ui.pick{ title = title, items = items }
    if not choice then return quiet(pwhy, pdetail) end
    if choice == "@new" then
      rex.client.queue("session.new")
      return
    end

    local app
    for _, m in ipairs(res.matches or {}) do
      if m.id == choice then app = app_for(ctx.client_id, m.session_id) end
    end
    local args = { "focus", "--json", choice }
    if app then args[#args + 1] = "--app=" .. app end
    if TYPE_TASK then
      for _, m in ipairs(res.matches or {}) do
        if m.id == choice and m.owner_pid and m.owner_pid ~= 0 then
          args[#args + 1] = "--pid=" .. tostring(m.owner_pid)
        end
      end
      args[#args + 1] = "--type=" .. task
    end
    local f, ferr = rexpane(args)
    if not f then error(ferr, 0) end
    if app then return end
    local where = { session_id = f.session_id }
    if f.window_id and f.window_id ~= "" then where.window_id = f.window_id end
    rex.client.queue("session.select", where)
  end,
}

if KEY ~= "" then rex.bind(KEY, "rexpane") end
