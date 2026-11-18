-- DaVinciTopazBatch portable launcher v2.5.2 (per-user installation).
local root = os.getenv("LOCALAPPDATA") .. "\\DaVinciTopazBatch"
local python = root .. "\\runtime\\pythonw.exe"
local script = root .. "\\launcher.py"
local file = io.open(python, "rb")
if file then
    file:close()
    os.execute('start "" "' .. python .. '" "' .. script .. '"')
else
    print("Topaz 批量高清：请先运行一键安装器。")
end
