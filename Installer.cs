using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

class SetupWindow : Form {
    string payload, cancelFile;
    bool busy, closingRequested;
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    Dictionary<string, object> config = new Dictionary<string, object>();
    readonly Dictionary<string, TextBox> fields = new Dictionary<string, TextBox>();
    readonly List<Button> browseButtons = new List<Button>();
    readonly Label status = new Label();
    readonly TextBox log = new TextBox();
    readonly ProgressBar progress = new ProgressBar();
    readonly Button install = new Button(), detect = new Button(), exit = new Button();
    readonly CheckBox download = new CheckBox();

    public SetupWindow(string folder) {
        payload = folder;
        Text = "Topaz 批量高清 · Windows 离线安装器 v2.5.1";
        Font = new Font("Microsoft YaHei UI", 9F);
        ClientSize = new Size(780, 640); MinimumSize = new Size(760, 660);
        StartPosition = FormStartPosition.CenterScreen;
        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 3, RowCount = 13, Padding = new Padding(20), AutoSize = false };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 116));
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 78));
        for (int n = 0; n < 13; n++) layout.RowStyles.Add(new RowStyle(SizeType.Absolute, n == 0 ? 42 : n == 1 ? 44 : n < 7 ? 38 : n == 7 ? 32 : n == 8 ? 48 : n == 9 ? 24 : n == 10 ? 146 : n == 11 ? 44 : 26));
        var title = new Label { Text = "一键安装 · 自动识别本机软件和模型", Dock = DockStyle.Fill, Font = new Font(Font.FontFamily, 15F, FontStyle.Bold) };
        layout.Controls.Add(title, 0, 0); layout.SetColumnSpan(title, 3);
        var intro = new Label { Text = "需已安装 Resolve Studio 和 Topaz，并已登录、下载模型。\n内置 Python 和 FFmpeg，无需下载；保留已有队列、配置和输出。", Dock = DockStyle.Fill };
        layout.Controls.Add(intro, 0, 1); layout.SetColumnSpan(intro, 3);
        AddField(layout, 2, "resolve_lib", "Resolve 位置", true);
        AddField(layout, 3, "topaz", "Topaz 引擎", true);
        AddField(layout, 4, "metadata", "模型定义目录", false);
        AddField(layout, 5, "weights", "模型下载目录", false);
        AddField(layout, 6, "ffmpeg", "通用 FFmpeg", true);
        download.Text = "缺少通用视频工具时安装内置 FFmpeg（离线，无需下载）"; download.Checked = true; download.Dock = DockStyle.Fill;
        layout.Controls.Add(download, 0, 7); layout.SetColumnSpan(download, 3);
        status.Text = "正在检测安装环境…"; status.Dock = DockStyle.Fill;
        layout.Controls.Add(status, 0, 8); layout.SetColumnSpan(status, 3);
        progress.Dock = DockStyle.Fill; progress.Style = ProgressBarStyle.Marquee;
        layout.Controls.Add(progress, 0, 9); layout.SetColumnSpan(progress, 3);
        log.Multiline = true; log.ReadOnly = true; log.ScrollBars = ScrollBars.Vertical; log.Dock = DockStyle.Fill; log.BackColor = Color.White;
        layout.Controls.Add(log, 0, 10); layout.SetColumnSpan(log, 3);
        var buttons = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.RightToLeft };
        exit.Text = "关闭"; exit.Size = new Size(90, 34); exit.Click += delegate { Close(); };
        install.Text = "安装 / 更新"; install.Size = new Size(142, 34); install.BackColor = Color.FromArgb(36, 107, 162); install.ForeColor = Color.White; install.FlatStyle = FlatStyle.Flat;
        install.Click += delegate { Install(); };
        AcceptButton = install;
        detect.Text = "重新检测"; detect.Size = new Size(110, 34); detect.Click += delegate { Detect(); };
        buttons.Controls.Add(exit); buttons.Controls.Add(install); buttons.Controls.Add(detect);
        layout.Controls.Add(buttons, 0, 11); layout.SetColumnSpan(buttons, 3);
        var footer = new Label { Text = "不包含 Topaz 软件或模型。安装后：工作区 → 脚本 → Utility → Topaz Batch", Dock = DockStyle.Fill, ForeColor = Color.DimGray };
        layout.Controls.Add(footer, 0, 12); layout.SetColumnSpan(footer, 3);
        Controls.Add(layout);
        Shown += delegate { Detect(); };
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (!busy) return;
            e.Cancel = true; closingRequested = true;
            if (!String.IsNullOrEmpty(cancelFile)) File.WriteAllText(cancelFile, "cancel");
            status.Text = "已请求取消；正在结束当前校验或文件写入，完成后自动关闭。";
        };
    }
    void AddField(TableLayoutPanel layout, int row, string key, string label, bool file) {
        layout.Controls.Add(new Label { Text = label, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft }, 0, row);
        var box = new TextBox { Dock = DockStyle.Fill }; fields[key] = box; layout.Controls.Add(box, 1, row);
        var browse = new Button { Text = "选择…", Dock = DockStyle.Fill };
        browseButtons.Add(browse);
        browse.Click += delegate {
            if (file) {
                using (var dialog = new OpenFileDialog()) {
                    dialog.Title = label; dialog.Filter = key == "resolve_lib" ? "Resolve (Resolve.exe / fusionscript.dll)|Resolve.exe;fusionscript.dll" : "程序|*.exe";
                    if (dialog.ShowDialog(this) == DialogResult.OK) box.Text = dialog.FileName;
                }
            } else using (var dialog = new FolderBrowserDialog()) { dialog.Description = label; if (dialog.ShowDialog(this) == DialogResult.OK) box.Text = dialog.SelectedPath; }
        };
        layout.Controls.Add(browse, 2, row);
    }
    string Quote(string value) { return "\"" + value.Replace("\"", "\\\"") + "\""; }
    string Run(string arguments, bool showLog, out int code) {
        var start = new ProcessStartInfo(Path.Combine(payload, "runtime", "python.exe"), Quote(Path.Combine(payload, "installer_core.py")) + " " + arguments);
        start.UseShellExecute = false; start.CreateNoWindow = true; start.RedirectStandardOutput = true; start.RedirectStandardError = true;
        start.StandardOutputEncoding = Encoding.UTF8; start.StandardErrorEncoding = Encoding.UTF8;
        start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        var output = new StringBuilder();
        using (var process = new Process { StartInfo = start }) {
            process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e) {
                if (e.Data == null) return;
                lock (output) output.AppendLine(e.Data);
                if (showLog) BeginInvoke((Action)delegate { log.AppendText(e.Data + Environment.NewLine); if (!closingRequested) status.Text = e.Data; });
            };
            process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) {
                if (e.Data == null) return;
                lock (output) output.AppendLine(e.Data);
                if (showLog) BeginInvoke((Action)delegate { log.AppendText(e.Data + Environment.NewLine); });
            };
            process.Start(); process.BeginOutputReadLine(); process.BeginErrorReadLine(); process.WaitForExit(); code = process.ExitCode;
        }
        return output.ToString();
    }
    void SetBusy(bool value) {
        busy = value; install.Enabled = detect.Enabled = download.Enabled = !value;
        foreach (var field in fields.Values) field.Enabled = !value;
        foreach (var button in browseButtons) button.Enabled = !value;
        progress.Style = value ? ProgressBarStyle.Marquee : ProgressBarStyle.Blocks;
        progress.Value = 0; exit.Text = value ? "取消" : "关闭";
    }
    async void Detect() {
        if (busy) return;
        SetBusy(true); status.Text = "正在自动检测…";
        try {
            // Preserve current edits. First launch sends no overrides and discovers this PC.
            string arguments = "--detect";
            if (config.Count > 0) {
                var values = new Dictionary<string, object>();
                foreach (var pair in fields) values[pair.Key] = pair.Value.Text.Trim();
                string input = Path.Combine(payload, "detect-" + Guid.NewGuid().ToString("N") + ".json");
                File.WriteAllText(input, json.Serialize(new Dictionary<string, object> { { "config", values } }), new UTF8Encoding(false));
                arguments += " --input " + Quote(input);
            }
            string text = await Task.Run(() => { int code; string result = Run(arguments, false, out code); if (code != 0) throw new Exception(result); return result; });
            var data = json.Deserialize<Dictionary<string, object>>(text);
            config = (Dictionary<string, object>)data["config"];
            foreach (var pair in fields) pair.Value.Text = pair.Key == "resolve_lib" && config.ContainsKey("resolve_input") && !String.IsNullOrEmpty(Convert.ToString(config["resolve_input"])) ? Convert.ToString(config["resolve_input"]) : config.ContainsKey(pair.Key) ? Convert.ToString(config[pair.Key]) : "";
            var models = json.Deserialize<string[]>(json.Serialize(data["models"]));
            var problems = json.Deserialize<string[]>(json.Serialize(data["issues"]));
            status.Text = problems.Length == 0 ? "检测完成。增强模型：" + String.Join("、", models) : String.Join("；", problems);
            log.AppendText("安装目录：" + Convert.ToString(data["target"]) + Environment.NewLine + status.Text + Environment.NewLine);
            if (config.ContainsKey("resolve_lib")) log.AppendText("Resolve 脚本接口：" + Convert.ToString(config["resolve_lib"]) + Environment.NewLine);
        } catch (Exception error) { status.Text = "检测失败，可修正路径后重试。"; log.AppendText(error.Message + Environment.NewLine); }
        finally { SetBusy(false); if (closingRequested) Close(); }
    }
    async void Install() {
        if (busy) return;
        SetBusy(true); status.Text = "正在校验安装参数…";
        try {
        foreach (var pair in fields) config[pair.Key] = pair.Value.Text.Trim();
        string ffmpeg = Convert.ToString(config["ffmpeg"]);
        config["ffprobe"] = String.IsNullOrEmpty(ffmpeg) ? "" : Path.Combine(Path.GetDirectoryName(ffmpeg), "ffprobe.exe");
        string input = Path.Combine(payload, "install-" + Guid.NewGuid().ToString("N") + ".json");
        cancelFile = input + ".cancel";
        var request = new Dictionary<string, object> { { "config", config }, { "download", download.Checked }, { "cancel_path", cancelFile } };
        File.WriteAllText(input, json.Serialize(request), new UTF8Encoding(false));
        status.Text = "正在安装…";
            int result = await Task.Run(() => { int code; Run("--input " + Quote(input), true, out code); return code; });
            status.Text = result == 0 ? "安装完成。请从达芬奇的工作区 → 脚本 → Utility 打开。" : "安装未完成，请查看下方原因。修正后可直接重试。";
            SetBusy(false); progress.Value = result == 0 ? 100 : 0;
        } catch (Exception error) { SetBusy(false); status.Text = "安装失败：" + error.Message; log.AppendText(error.ToString()); }
        finally { if (closingRequested) Close(); }
    }
}

class Program {
    [STAThread] static void Main() {
        Application.EnableVisualStyles(); Application.SetCompatibleTextRenderingDefault(false);
        try {
            string folder = Path.Combine(Path.GetTempPath(), "TopazBatchSetup", Guid.NewGuid().ToString("N")); Directory.CreateDirectory(folder);
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("Payload.zip")) {
                if (stream == null) throw new Exception("安装资源缺失，请重新取得完整安装包。");
                using (var archive = new ZipArchive(stream, ZipArchiveMode.Read)) {
                    foreach (var entry in archive.Entries) {
                        string target = Path.GetFullPath(Path.Combine(folder, entry.FullName));
                        if (!target.StartsWith(folder + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase)) throw new Exception("安装包路径校验失败。");
                        if (entry.FullName.EndsWith("/")) { Directory.CreateDirectory(target); continue; }
                        Directory.CreateDirectory(Path.GetDirectoryName(target));
                        using (var source = entry.Open()) using (var dest = File.Create(target)) source.CopyTo(dest);
                    }
                }
            }
            Application.Run(new SetupWindow(folder));
        } catch (Exception error) { MessageBox.Show(error.Message, "Topaz 安装器无法启动", MessageBoxButtons.OK, MessageBoxIcon.Error); }
    }
}
