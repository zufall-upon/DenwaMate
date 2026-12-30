// DenwaMate for Windows: a notification area (tray) application that runs the
// installed reception in WSL without a console window, and shows the installer
// scripts' questions and results in its own window. Built by build_tray.ps1
// with the C# compiler of the Visual Studio Build Tools; .NET Framework only.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("DenwaMate")]
[assembly: AssemblyProduct("DenwaMate")]

namespace DenwaMate
{
    internal static class Program
    {
        internal const string Title = "DenwaMate";

        [STAThread]
        private static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            try { return Run(args); }
            catch (Exception error)
            {
                Dialogs.Error("DenwaMateでエラーが起きました。\n\n" + error.Message);
                return 1;
            }
        }

        private static int Run(string[] args)
        {
            string here = Path.GetDirectoryName(Application.ExecutablePath);
            string command = args.Length > 0 ? args[0] : "";
            if (command == "--run-uninstall" && args.Length == 2) return Modes.RunUninstall(args[1]);
            if (command == "--update" && args.Length == 2) return Modes.Update(Path.GetFullPath(args[1]));
            if (!File.Exists(Path.Combine(here, "install.json")))
            {
                // The folder of the update launcher (DenwaMate.cmd), not of an installation.
                string launcher = Path.Combine(here, "DenwaMate.cmd");
                if (command == "" && File.Exists(launcher)) return Modes.Update(launcher);
                Dialogs.Error("install.json がありません。導入先のDenwaMateから起動してください。");
                return 1;
            }
            Installation install = Installation.Load(here);
            switch (command)
            {
                case "": return TrayApp.RunSingle(install);
                case "--stop":
                    bool quiet = args.Length > 1 && (args[1].Equals("/quiet", StringComparison.OrdinalIgnoreCase) || args[1] == "--quiet");
                    return Modes.Stop(install, quiet);
                case "--enable-phone": return Modes.EnablePhone(install);
                case "--enable-fixed-line": return Modes.EnableFixedLine(install);
                case "--uninstall": return Modes.Uninstall(install);
                case "--open": return TrayApp.Signal(install, "open") ? 0 : 1;
                case "--menu": return TrayApp.Signal(install, "menu") ? 0 : 1;
                case "--exit": return TrayApp.Signal(install, "exit") ? 0 : 1;
                default:
                    Dialogs.Error("使えない起動オプションです: " + command);
                    return 2;
            }
        }
    }

    // The values install.json records; the same command line the installer used.
    internal sealed class Installation
    {
        internal string Root, Id, Distro, App, Private, Scripts;
        internal int Port;
        internal bool HeadsetSwitch;

        internal static Installation Load(string root)
        {
            var data = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                File.ReadAllText(Path.Combine(root, "install.json"), Encoding.UTF8));
            if (Text(data, "product") != "DenwaMate" ||
                !string.Equals(Path.GetFullPath(Text(data, "install_root")).TrimEnd('\\'),
                    Path.GetFullPath(root).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("この場所の導入記録ではありません。");
            var result = new Installation
            {
                Root = root, Id = Text(data, "install_id"), Distro = Text(data, "distro"),
                App = Text(data, "wsl_app"), Private = Text(data, "wsl_private"), Scripts = Text(data, "wsl_scripts"),
                Port = Convert.ToInt32(data["port"]),
                HeadsetSwitch = !data.ContainsKey("headset_switch") || Convert.ToBoolean(data["headset_switch"])
            };
            foreach (string value in new[] { result.Distro, result.App, result.Private, result.Scripts })
                if (value.Length == 0 || value.IndexOf('"') >= 0) throw new InvalidDataException("導入記録の値を確認できません。");
            return result;
        }

        private static string Text(Dictionary<string, object> data, string key)
        {
            object value;
            return data.TryGetValue(key, out value) && value != null ? value.ToString() : "";
        }

        internal string Url { get { return "http://127.0.0.1:" + Port + "/"; } }

        internal string LogDirectory
        {
            get
            {
                string path = Path.Combine(Root, "logs");
                Directory.CreateDirectory(path);
                return path;
            }
        }

        // wsl.exe keeps quotes around -d literally, so the name is passed plain.
        internal ProcessStartInfo Server()
        {
            string environment = "\"DENWAMATE_PRIVATE=" + Private + "\" \"DENWAMATE_BRIDGE=" + App + "/.denwamate/bridge\" DENWAMATE_TRAY=1";
            if (!HeadsetSwitch) environment += " DENWAMATE_HEADSET_SWITCH=0";
            string arguments = "-d " + Distro + " --cd \"" + App + "\" -e env " + environment +
                " \"" + Private + "/.sortie-env/python/bin/python\" -B \"" + App + "/tools/windows_launcher.py\"";
            if (Port != 8765) arguments += " --port " + Port;
            var info = Hidden.StartInfo(Hidden.Wsl, arguments);
            // Where the fixed-line network record is (WSL sees it as a /mnt path),
            // so that the setup screen can tell whether that setting is done.
            info.EnvironmentVariables["DENWAMATE_FIXED_LINE_RECORD"] = FixedLineRecord;
            string shared = info.EnvironmentVariables["WSLENV"];
            info.EnvironmentVariables["WSLENV"] = (string.IsNullOrEmpty(shared) ? "" : shared + ":") + "DENWAMATE_FIXED_LINE_RECORD/p";
            return info;
        }

        internal static string FixedLineRecord
        {
            get
            {
                return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "DenwaMate", "fixed-line-network.json");
            }
        }

        internal ProcessStartInfo StopCommand()
        {
            return Hidden.StartInfo(Hidden.Wsl, "-d " + Distro + " -e sh \"" + Scripts + "/wsl-stop.sh\" \"" + App + "\"");
        }

        internal ProcessStartInfo Script(string name, string arguments)
        {
            return Hidden.PowerShellFile(Path.Combine(Root, name), arguments);
        }

        // "call", "standby", "stopped", or null when DenwaMate does not answer.
        internal string ReceptionState()
        {
            ReceptionStatus status = Status();
            return status == null ? null : status.State;
        }

        internal ReceptionStatus Status()
        {
            try
            {
                var request = (HttpWebRequest)WebRequest.Create(Url + "tray-status");
                request.Proxy = null;
                request.AllowAutoRedirect = false;
                request.Timeout = 2000;
                request.ReadWriteTimeout = 2000;
                using (var response = request.GetResponse())
                using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                    return ReceptionStatus.Parse(reader.ReadToEnd());
            }
            catch (Exception) { return null; }
        }

        internal void OpenScreen()
        {
            try { Process.Start(new ProcessStartInfo(Url) { UseShellExecute = true }); }
            catch (Exception) { Dialogs.Error("ブラウザを開けませんでした。ブラウザで次のアドレスを開いてください。\n\n" + Url); }
        }
    }

    // The /tray-status reply: the state, a failed reception whose call may still
    // be connected (DenwaMate never ends a call for such a failure), and the
    // latest request from the setup screen to register the phone worker.
    internal sealed class ReceptionStatus
    {
        internal string State, LeftId, LeftResult;
        internal int EnablePhone, EnableFixedLine;

        internal static ReceptionStatus Parse(string json)
        {
            var data = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
            var status = new ReceptionStatus { State = data["state"] as string };
            object value;
            if (data.TryGetValue("enable_phone", out value) && value is int) status.EnablePhone = (int)value;
            if (data.TryGetValue("enable_fixed_line", out value) && value is int) status.EnableFixedLine = (int)value;
            var left = data.TryGetValue("left_call", out value) ? value as Dictionary<string, object> : null;
            if (left != null)
            {
                status.LeftId = left["id"] as string;
                status.LeftResult = left["result"] as string;
            }
            return status;
        }
    }

    // One notification for each failed reception that left its call.
    internal sealed class LeftCallNotice
    {
        private string shown;

        internal string Title, Text;

        internal bool Take(ReceptionStatus status)
        {
            if (status == null || string.IsNullOrEmpty(status.LeftId) || status.LeftId == shown) return false;
            shown = status.LeftId;
            bool connected = status.LeftResult == "left-connected";
            Title = connected ? "通話がつながったままです" : "通話がつながったままの可能性があります";
            Text = (connected ? "通話がつながったままです。" : "通話の状態を確認できません。") +
                "AI受付はエラーで止まりました。DenwaMateは電話を切りません。スマホで通話に出るか、切ってください。";
            return true;
        }
    }

    // Child processes with their own invisible console and redirected pipes.
    internal static class Hidden
    {
        internal static readonly string System32 = Environment.GetFolderPath(Environment.SpecialFolder.System);
        internal static readonly string Wsl = Path.Combine(System32, "wsl.exe");
        internal static readonly string PowerShell = Path.Combine(System32, "WindowsPowerShell\\v1.0\\powershell.exe");

        internal static ProcessStartInfo StartInfo(string file, string arguments)
        {
            var info = new ProcessStartInfo(file, arguments)
            {
                UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = new UTF8Encoding(false), StandardErrorEncoding = new UTF8Encoding(false),
                WorkingDirectory = System32
            };
            // Windows PowerShell needs its own module path, even when started from pwsh.
            info.EnvironmentVariables.Remove("PSModulePath");
            info.EnvironmentVariables["WSL_UTF8"] = "1";
            info.EnvironmentVariables["DENWAMATE_GUI"] = "1";
            return info;
        }

        internal static ProcessStartInfo PowerShellFile(string script, string arguments)
        {
            return StartInfo(PowerShell, "-NoProfile -ExecutionPolicy Bypass -File \"" + script + "\"" +
                (arguments.Length > 0 ? " " + arguments : ""));
        }
    }

    // One hidden process whose output is delivered line by line on the UI thread.
    internal sealed class Job
    {
        private readonly Control ui;
        private Process process;
        internal event Action<string> Line;
        internal event Action<int> Finished;
        internal bool Running { get; private set; }

        internal Job(Control owner) { ui = owner; }

        internal void Start(ProcessStartInfo info)
        {
            process = new Process { StartInfo = info };
            DataReceivedEventHandler receive = (sender, e) =>
            {
                if (e.Data == null) return;
                string text = e.Data.Trim('\0', '\uFEFF', '\r');
                Post(() => { if (Line != null) Line(text); });
            };
            process.OutputDataReceived += receive;
            process.ErrorDataReceived += receive;
            process.Start();
            Running = true;
            process.BeginOutputReadLine();
            process.BeginErrorReadLine();
            var waiter = new Thread(() =>
            {
                process.WaitForExit(); // Also drains both redirected streams.
                int code = process.ExitCode;
                Post(() => { Running = false; if (Finished != null) Finished(code); });
            }) { IsBackground = true };
            waiter.Start();
        }

        internal void Answer(string text)
        {
            try { process.StandardInput.WriteLine(text); process.StandardInput.Flush(); }
            catch (IOException) { }
            catch (InvalidOperationException) { }
        }

        // Without the UI thread's queue: true when the process has ended.
        internal bool WaitForExit(int milliseconds) { return process.WaitForExit(milliseconds); }

        private void Post(Action action)
        {
            try { ui.BeginInvoke(action); }
            catch (InvalidOperationException) { }
        }
    }

    internal sealed class Log
    {
        private readonly string path;
        private readonly Queue<string> recent = new Queue<string>();
        private readonly object gate = new object();
        internal string FilePath { get { return path; } }

        internal Log(string directory, string name, bool rotate)
        {
            path = Path.Combine(directory, name);
            try
            {
                if (rotate && File.Exists(path))
                {
                    File.Delete(path + ".1");
                    File.Move(path, path + ".1");
                }
            }
            catch (IOException) { }
        }

        internal void Add(string line)
        {
            lock (gate)
            {
                // The error window shows messages only; traces stay in the file.
                if (line.Length > 0 && !char.IsWhiteSpace(line[0]) &&
                    !line.StartsWith("Traceback", StringComparison.Ordinal) && !line.StartsWith("tray:", StringComparison.Ordinal))
                    recent.Enqueue(line);
                while (recent.Count > 6) recent.Dequeue();
                try { File.AppendAllText(path, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss ") + line + "\r\n", Encoding.UTF8); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        internal string Tail { get { lock (gate) return string.Join("\n", recent.ToArray()); } }
    }

    internal static class Dialogs
    {
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int MessageBox(IntPtr owner, string text, string caption, uint type);

        // In front of other windows: there is no console or main window to own it.
        private const uint Front = 0x00010000 | 0x00040000;

        internal static void Error(string text) { MessageBox(IntPtr.Zero, text, Program.Title, 0x10 | Front); }

        internal static void Info(string text) { MessageBox(IntPtr.Zero, text, Program.Title, 0x40 | Front); }

        // "いいえ" is the default answer.
        internal static bool Confirm(string text) { return MessageBox(IntPtr.Zero, text, Program.Title, 0x4 | 0x20 | 0x100 | Front) == 6; }

        // Asked before stopping during a call. Nothing is ever force-killed.
        internal static DialogResult DuringCall()
        {
            using (var form = new Window("通話中です", 520, 210))
            {
                form.AddText("通話中です。受付画面で通話を終えてから、終了してください。\n\n" +
                    "このまま終了すると、Ctrl+Cと同じ安全な方法で受付を止めます。\n通話が残る場合は、スマホで切ってください。");
                var open = form.AddButton("受付画面を開く", DialogResult.Retry);
                form.AddButton("このまま終了する", DialogResult.Yes);
                form.CancelButton = form.AddButton("やめる", DialogResult.Cancel);
                form.AcceptButton = open;
                form.TopMost = true;
                return form.ShowDialog();
            }
        }
    }

    internal class Window : Form
    {
        protected readonly FlowLayoutPanel Buttons = new FlowLayoutPanel();
        protected readonly Panel Body = new Panel();

        internal Window(string heading, int width, int height)
        {
            Text = Program.Title + " - " + heading;
            Font = SystemFonts.MessageBoxFont;
            AutoScaleDimensions = new SizeF(96F, 96F);
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(width, height);
            StartPosition = FormStartPosition.CenterScreen;
            MinimizeBox = MaximizeBox = false;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            Icon = Art.Icon(SystemInformation.IconSize);
            Body.Dock = DockStyle.Fill;
            Body.Padding = new Padding(14);
            Buttons.Dock = DockStyle.Bottom;
            Buttons.FlowDirection = FlowDirection.RightToLeft;
            Buttons.Padding = new Padding(8);
            Buttons.AutoSize = true;
            Controls.Add(Body);
            Controls.Add(Buttons);
        }

        internal void AddText(string text)
        {
            Body.Controls.Add(new Label { Text = text, Dock = DockStyle.Fill });
        }

        internal Button AddButton(string text, DialogResult result)
        {
            var button = new Button { Text = text, AutoSize = true, DialogResult = result, Padding = new Padding(6, 2, 6, 2) };
            Buttons.Controls.Add(button);
            button.BringToFront();
            Buttons.Controls.SetChildIndex(button, 0);
            return button;
        }
    }

    // Progress, questions and result of one installer script, without a console.
    internal sealed class ScriptWindow : Window
    {
        private readonly TextBox output = new TextBox();
        private readonly Label state = new Label();
        private readonly ProgressBar progress = new ProgressBar();
        private readonly Button yes, no, close;
        private readonly Job job;
        private readonly Log log;
        private readonly bool lazy;
        private bool asking, shown;
        internal bool Warned { get; private set; }
        // Lines that a lazy window does not appear for.
        internal Func<string, bool> Routine;
        internal event Action<int> Done;
        internal bool Running { get { return job.Running; } }

        // lazy: appear only when the script has something to say.
        internal ScriptWindow(string heading, string working, Log record, bool appearOnOutput) : base(heading, 640, 400)
        {
            lazy = appearOnOutput;
            log = record;
            output.Multiline = true;
            output.ReadOnly = true;
            output.ScrollBars = ScrollBars.Vertical;
            output.BackColor = SystemColors.Window;
            output.Dock = DockStyle.Fill;
            output.TabStop = false;
            state.Text = working;
            state.Dock = DockStyle.Top;
            state.AutoSize = false;
            state.Height = 44;
            progress.Style = ProgressBarStyle.Marquee;
            progress.Dock = DockStyle.Bottom;
            progress.Height = 10;
            Body.Controls.Add(output);
            Body.Controls.Add(state);
            Body.Controls.Add(progress);
            close = AddButton("閉じる", DialogResult.None);
            no = AddButton("いいえ", DialogResult.None);
            yes = AddButton("はい", DialogResult.None);
            yes.Visible = no.Visible = close.Visible = false;
            yes.Click += (s, e) => Reply("yes");
            no.Click += (s, e) => Reply("");
            close.Click += (s, e) => Close();
            var handle = Handle; // Output can arrive before the window is shown.
            job = new Job(this);
            job.Line += Receive;
            job.Finished += Complete;
            FormClosing += (s, e) =>
            {
                if (!job.Running) return;
                if (asking) Reply("");
                e.Cancel = true; // A change in progress is never cut off.
                if (lazy) Hide();
            };
        }

        internal bool Spoke { get { return shown; } }

        internal void Run(ProcessStartInfo info)
        {
            if (!lazy) Reveal();
            job.Start(info);
        }

        private void Reveal()
        {
            shown = true;
            if (!Visible) Show();
            Activate();
        }

        private void Receive(string line)
        {
            log.Add(line);
            if (line.StartsWith("@@ASK:", StringComparison.Ordinal))
            {
                asking = true;
                state.Text = line.Substring(6).Replace(" yes と入力してください", "「はい」を選んでください");
                progress.Visible = false;
                yes.Visible = no.Visible = true;
                Reveal();
                ActiveControl = no;
                TopMost = true;
                return;
            }
            if (line.Contains("できませんでした")) Warned = true;
            if (line.Length == 0 && output.TextLength == 0) return;
            output.AppendText(line + "\r\n");
            if (!shown && line.Length > 0 && (Routine == null || !Routine(line))) Reveal();
        }

        private void Reply(string answer)
        {
            if (!asking) return;
            asking = false;
            TopMost = false;
            yes.Visible = no.Visible = false;
            progress.Visible = true;
            state.Text = "処理しています...";
            log.Add(answer == "yes" ? "(はい)" : "(いいえ)");
            job.Answer(answer);
        }

        private void Complete(int code)
        {
            asking = false;
            yes.Visible = no.Visible = progress.Visible = false;
            close.Visible = true;
            state.Text = code == 0 ? "完了しました。" : "完了できませんでした。下の内容を確認してください。";
            ActiveControl = close;
            if (Done != null) Done(code);
        }

        internal void Report(string text) { state.Text = text; }
    }

    internal static class Art
    {
        // denwamate.ico is the single icon file: embedded here and in the executable.
        internal static Icon Icon(Size size)
        {
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("denwamate.ico"))
                return new Icon(stream, size);
        }
    }

    // The safe stop: the same request as Ctrl+C, through the installed wsl-stop.sh.
    internal static class SafeStop
    {
        // False: the person chose not to stop now.
        internal static bool Allowed(Installation install)
        {
            if (install.ReceptionState() != "call") return true;
            var choice = Dialogs.DuringCall();
            if (choice == DialogResult.Retry) install.OpenScreen();
            return choice == DialogResult.Yes;
        }
    }

    internal sealed class TrayApp : ApplicationContext
    {
        private readonly Installation install;
        private readonly Control ui = new Control();
        private readonly NotifyIcon icon = new NotifyIcon();
        private readonly ToolStripMenuItem statusItem;
        private readonly ContextMenuStrip menu = new ContextMenuStrip();
        private readonly System.Windows.Forms.Timer poll = new System.Windows.Forms.Timer();
        private readonly Log log;
        private Job server;
        private ScriptWindow preflight, enabling, fixing;
        private int enableTaken, fixedTaken;
        // Set when the fixed-line setting needs WSL restarted: after this tray has
        // stopped its reception and left, RunSingle restarts WSL and DenwaMate.
        private bool restartWsl;
        private bool ready, stopping, leaving, polling, slowNoted;
        private DateTime started;
        private readonly LeftCallNotice leftCall = new LeftCallNotice();
        private string lastState;

        private static string Name(Installation install, string kind)
        {
            using (var sha = SHA256.Create())
                return "Local\\DenwaMate-" + BitConverter.ToString(sha.ComputeHash(
                    Encoding.UTF8.GetBytes(Path.GetFullPath(install.Root).ToLowerInvariant()))).Replace("-", "").Substring(0, 24) + "-" + kind;
        }

        internal static bool Signal(Installation install, string kind)
        {
            EventWaitHandle handle;
            if (!EventWaitHandle.TryOpenExisting(Name(install, kind), out handle)) return false;
            using (handle) handle.Set();
            return true;
        }

        internal static int RunSingle(Installation install)
        {
            bool first;
            using (var mutex = new Mutex(true, Name(install, "tray"), out first))
            {
                if (!first)
                {
                    // Already in the notification area: show its screen instead.
                    if (!Signal(install, "open")) install.OpenScreen();
                    return 0;
                }
                var app = new TrayApp(install);
                Application.Run(app);
                if (!app.restartWsl) return app.exitCode;
            }
            // The single-instance lock is released: restart WSL, then this DenwaMate.
            Modes.ShutdownWsl();
            try { Process.Start(new ProcessStartInfo(Application.ExecutablePath) { UseShellExecute = false, WorkingDirectory = install.Root }); }
            catch (Exception error) { Dialogs.Error("DenwaMateを起動し直せませんでした。スタートメニューから起動してください。\n\n" + error.Message); return 1; }
            return 0;
        }

        private int exitCode;

        private TrayApp(Installation installation)
        {
            install = installation;
            var handle = ui.Handle;
            log = new Log(install.LogDirectory, "denwamate.log", true);
            var open = new ToolStripMenuItem("受付画面を開く");
            open.Font = new Font(open.Font, FontStyle.Bold);
            open.Click += (s, e) => OpenScreen();
            statusItem = new ToolStripMenuItem("待受の状態: 起動中") { Enabled = false };
            var enable = new ToolStripMenuItem("スマホ受付を有効にする");
            enable.Click += (s, e) => EnablePhone();
            var fixedLine = new ToolStripMenuItem("固定電話の通信を許可する");
            fixedLine.Click += (s, e) => EnableFixedLine();
            var logs = new ToolStripMenuItem("ログを開く");
            logs.Click += (s, e) => OpenLog();
            var exit = new ToolStripMenuItem("終了");
            exit.Click += (s, e) => Exit();
            menu.Items.AddRange(new ToolStripItem[] { open, statusItem, new ToolStripSeparator(), fixedLine, enable, logs, exit });
            icon.Icon = Art.Icon(SystemInformation.SmallIconSize);
            icon.ContextMenuStrip = menu;
            icon.Text = "DenwaMate - 起動中";
            icon.Visible = true;
            icon.DoubleClick += (s, e) => OpenScreen();
            Listen("open", OpenScreen);
            Listen("menu", () => { SetForegroundWindow(ui.Handle); menu.Show(Cursor.Position); });
            Listen("exit", Exit);
            Listen("fixed", EnableFixedLine);
            // Windows ends processes with a higher level first: this one has to
            // stop the reception while its wsl.exe (default 0x280) is still there.
            SetProcessShutdownParameters(0x2FF, 0);
            SystemEvents.SessionEnded += (s, e) => StopForSessionEnd();
            poll.Interval = 2000;
            poll.Tick += (s, e) => Poll();
            ui.BeginInvoke((Action)Prepare);
        }

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr window);

        [DllImport("kernel32.dll")]
        private static extern bool SetProcessShutdownParameters(uint level, uint flags);

        // Sign-out, restart or shutdown. A new wsl.exe cannot start any more
        // (Windows shows error 0xc0000142), so the running one passes the stop
        // on to windows_launcher.py. Windows waits about five seconds.
        private void StopForSessionEnd()
        {
            if (server == null || !server.Running) return;
            stopping = true; // The end of the reception is expected: no error window.
            poll.Stop();
            server.Answer("session-end");
            log.Add("tray: Windows is ending the session, reception " + (server.WaitForExit(4000) ? "stopped" : "still stopping"));
        }

        private void Listen(string kind, Action action)
        {
            var handle = new EventWaitHandle(false, EventResetMode.AutoReset, Name(install, kind));
            ThreadPool.RegisterWaitForSingleObject(handle, (s, timedOut) =>
            {
                try { ui.BeginInvoke(action); } catch (InvalidOperationException) { }
            }, null, -1, false);
        }

        // Before starting: replace an older phone worker, or recover a lost one.
        private void Prepare()
        {
            try
            {
                preflight = new ScriptWindow("起動の準備", "DenwaMateを起動する前に確認しています...", log, true);
                preflight.Done += code =>
                {
                    if (code == 6)
                    {
                        preflight.Report("スマホ受付の通話workerが登録されていないため、DenwaMateは起動していません。");
                        preflight.FormClosed += (s, e) => Leave(6);
                        if (!preflight.Visible) preflight.Show();
                        preflight.Activate();
                        SetState("停止");
                        Notify(ToolTipIcon.Error, "DenwaMateは起動していません。通話workerの登録を確認してください。");
                        return;
                    }
                    if (preflight.Spoke && code == 2) preflight.Report("開発者モードがオフのため、通話workerは登録していません。DenwaMateは起動します。");
                    else if (preflight.Spoke && code != 0) preflight.Report("通話workerは入れ替えていません。DenwaMateは起動します。");
                    if (!stopping) StartServer();
                };
                preflight.Run(install.Script("Enable-PhoneReception.ps1", "-OnlyIfOutdated"));
            }
            catch (Exception error) { Fail("DenwaMateを起動できませんでした。\n\n" + error.Message); }
        }

        private void StartServer()
        {
            try
            {
                server = new Job(ui);
                server.Line += line => log.Add(line);
                server.Finished += ServerFinished;
                started = DateTime.Now;
                enableTaken = fixedTaken = 0; // A new server counts its requests from zero.
                server.Start(install.Server());
                poll.Start();
            }
            catch (Exception error) { Fail("DenwaMateを起動できませんでした。\n\n" + error.Message); }
        }

        private void Poll()
        {
            if (polling || stopping) return;
            polling = true;
            ThreadPool.QueueUserWorkItem(_ =>
            {
                ReceptionStatus status = install.Status();
                try { ui.BeginInvoke((Action)(() => Observe(status))); } catch (InvalidOperationException) { }
            });
        }

        private void Observe(ReceptionStatus status)
        {
            polling = false;
            if (stopping || server == null || !server.Running) return;
            string state = status == null ? null : status.State;
            if (state != null) lastState = state;
            if (state == null)
            {
                SetState(ready ? "確認できません" : "起動中");
                if (!ready && !slowNoted && DateTime.Now - started > TimeSpan.FromSeconds(120))
                {
                    slowNoted = true;
                    Notify(ToolTipIcon.Warning, "起動に時間がかかっています。トレイの「ログを開く」で確認してください。");
                }
                return;
            }
            if (status.EnablePhone > enableTaken)
            {
                enableTaken = status.EnablePhone;
                log.Add("tray: phone worker registration requested from the screen");
                EnablePhone();
            }
            if (status.EnableFixedLine > fixedTaken)
            {
                fixedTaken = status.EnableFixedLine;
                log.Add("tray: fixed-line network setting requested from the screen");
                EnableFixedLine();
            }
            if (!ready)
            {
                ready = true;
                log.Add("tray: reception screen is answering");
                ThreadPool.QueueUserWorkItem(_ => RefreshEntry());
                Notify(ToolTipIcon.Info, "起動しました。タスクトレイのアイコンから受付画面を開けます。");
            }
            SetState(state == "call" ? "通話中" : state == "standby" ? "待受中" : "停止");
            if (leftCall.Take(status))
            {
                log.Add("tray: " + leftCall.Title);
                icon.ShowBalloonTip(30000, leftCall.Title, leftCall.Text, ToolTipIcon.Warning);
            }
        }

        // The update folder has its own copy of this program (it runs the update,
        // then starts this one). Keep it at the installed version, icon included.
        private void RefreshEntry()
        {
            string data = Path.GetDirectoryName(install.Root.TrimEnd('\\'));
            if (!string.Equals(Path.GetFileName(data), ".denwamate", StringComparison.OrdinalIgnoreCase)) return;
            string folder = Path.GetDirectoryName(data), entry = Path.Combine(folder, "DenwaMate.exe"), copy = entry + ".new";
            if (!File.Exists(entry) || !File.Exists(Path.Combine(folder, "DenwaMate.cmd"))) return;
            try
            {
                byte[] current = File.ReadAllBytes(Application.ExecutablePath);
                if (Convert.ToBase64String(File.ReadAllBytes(entry)) == Convert.ToBase64String(current)) return;
                File.WriteAllBytes(copy, current);
                File.Replace(copy, entry, null);
                log.Add("tray: entry program updated");
            }
            catch (Exception error)
            {
                log.Add("tray: entry program not updated, " + error.Message); // Tried again at the next start.
                try { File.Delete(copy); } catch (Exception) { }
            }
        }

        private void SetState(string label)
        {
            statusItem.Text = "待受の状態: " + label;
            icon.Text = "DenwaMate - " + label;
        }

        private void Notify(ToolTipIcon kind, string text) { icon.ShowBalloonTip(5000, Program.Title, text, kind); }

        private void OpenScreen()
        {
            if (server != null && server.Running && ready) install.OpenScreen();
            else Notify(ToolTipIcon.Info, "起動の準備中です。少し待ってから開いてください。");
        }

        // The same entry as the Start menu's "スマホ受付を有効にする", from the tray
        // menu or the setup screen (wizard 3/5). The script asks the person itself:
        // yes, developer mode, and the administrator approval for the headset switch.
        private void EnablePhone()
        {
            if (enabling != null && !enabling.IsDisposed)
            {
                if (!enabling.Visible) enabling.Show();
                enabling.Activate();
                return;
            }
            if (preflight != null && preflight.Running) { preflight.Activate(); return; }
            try
            {
                var window = new ScriptWindow("スマホ受付を有効にする", "スマホ受付の状態を確認しています...", log, false);
                window.FormClosed += (s, e) => { if (enabling == window) enabling = null; };
                enabling = window;
                window.Run(install.Script("Enable-PhoneReception.ps1", ""));
            }
            catch (Exception error)
            {
                enabling = null;
                Dialogs.Error("スマホ受付を有効にする画面を開けませんでした。\n\n" + error.Message);
            }
        }

        // "固定電話の通信を許可する": the tray menu, the Start menu or the setup screen.
        // The script explains WSL mirrored mode and the firewall rules and asks
        // with yes/no buttons (one administrator approval for the firewall).
        private void EnableFixedLine()
        {
            if (fixing != null && !fixing.IsDisposed)
            {
                if (!fixing.Visible) fixing.Show();
                fixing.Activate();
                return;
            }
            try
            {
                var window = new ScriptWindow("固定電話の通信を許可する", "固定電話の通信の設定を確認しています...", log, false);
                window.FormClosed += (s, e) => { if (fixing == window) fixing = null; };
                window.Done += code =>
                {
                    if (code != 20) return;
                    window.Report("WSLを再起動するため、DenwaMateをいったん終了します。");
                    RestartForWsl();
                };
                fixing = window;
                window.Run(install.Script("Enable-FixedLine.ps1", ""));
            }
            catch (Exception error)
            {
                fixing = null;
                Dialogs.Error("固定電話の通信を許可する画面を開けませんでした。\n\n" + error.Message);
            }
        }

        // Mirrored networking takes effect after WSL restarts. Stop the reception
        // safely first (never during a call without the person's choice).
        private void RestartForWsl()
        {
            if (stopping || leaving) return;
            if (server == null || !server.Running) { restartWsl = true; Leave(0); return; }
            bool allowed;
            asking = true;
            try { allowed = SafeStop.Allowed(install); }
            finally { asking = false; }
            if (!allowed) { Notify(ToolTipIcon.Info, "WSLは再起動していません。あとでPCを再起動すると反映されます。"); return; }
            restartWsl = true;
            stopping = true;
            SetState("終了しています");
            Notify(ToolTipIcon.Info, "WSLを再起動するため、DenwaMateをいったん終了します...");
            RequestStop(1);
        }

        private void OpenLog()
        {
            if (!File.Exists(log.FilePath)) log.Add("tray: log opened");
            try { Process.Start("notepad.exe", "\"" + log.FilePath + "\""); }
            catch (Exception) { Dialogs.Info("ログの場所:\n" + log.FilePath); }
        }

        private bool asking;

        private void Exit()
        {
            if (stopping || asking || leaving) return;
            if (preflight != null && preflight.Running)
            {
                preflight.Activate();
                Notify(ToolTipIcon.Info, "起動の準備中です。表示された確認に答えてから、終了してください。");
                return;
            }
            if (enabling != null && enabling.Running)
            {
                enabling.Activate();
                Notify(ToolTipIcon.Info, "スマホ受付の登録中です。表示された確認に答えてから、終了してください。");
                return;
            }
            if (fixing != null && fixing.Running)
            {
                fixing.Activate();
                Notify(ToolTipIcon.Info, "固定電話の通信の設定中です。表示された確認に答えてから、終了してください。");
                return;
            }
            if (server == null || !server.Running) { Leave(0); return; }
            asking = true;
            bool allowed;
            try { allowed = SafeStop.Allowed(install); }
            finally { asking = false; }
            if (!allowed || stopping) return;
            stopping = true;
            SetState("終了しています");
            Notify(ToolTipIcon.Info, "DenwaMateを終了しています...");
            RequestStop(1);
        }

        private void RequestStop(int attempt)
        {
            var stop = new Job(ui);
            stop.Line += line => log.Add(line);
            stop.Finished += code =>
            {
                if (code != 0) { StopFailed(); return; }
                var until = DateTime.Now.AddSeconds(20);
                var wait = new System.Windows.Forms.Timer { Interval = 200 };
                wait.Tick += (s, e) =>
                {
                    if (!server.Running) { wait.Stop(); Leave(0); return; }
                    if (DateTime.Now < until) return;
                    wait.Stop();
                    // The reception may still have been starting at the first request.
                    if (attempt < 2) RequestStop(attempt + 1); else StopFailed();
                };
                wait.Start();
            };
            try { stop.Start(install.StopCommand()); }
            catch (Exception error) { log.Add("tray: " + error.Message); StopFailed(); }
        }

        private void StopFailed()
        {
            stopping = false;
            if (server == null || !server.Running) { Leave(0); return; }
            Dialogs.Error("停止を確認できませんでした。受付画面で通話を終えてから、もう一度「終了」を選んでください。\n強制終了はしていません。\n\nログ: " + log.FilePath);
        }

        private void ServerFinished(int code)
        {
            poll.Stop();
            log.Add("tray: reception ended, exit " + code);
            if (stopping) return; // The stop request finishes the exit.
            if (code == 0)
            {
                // Stopped by another entry (stop, update or uninstall).
                SetState("停止");
                Notify(ToolTipIcon.Info, "DenwaMateを停止しました。");
                var wait = new System.Windows.Forms.Timer { Interval = 2500 };
                wait.Tick += (s, e) => { wait.Stop(); Leave(0); };
                wait.Start();
                return;
            }
            Fail((lastState == "call" ? "通話がつながったままの可能性があります。スマホで確認してください。\n\n" : "") +
                (ready ? "DenwaMateがエラーで停止しました。" : "DenwaMateを起動できませんでした。") +
                "\n\n" + log.Tail + "\n\nログ: " + log.FilePath);
        }

        private void Fail(string text)
        {
            if (leaving) return;
            SetState("停止");
            Notify(ToolTipIcon.Error, "DenwaMateは停止しています。");
            Dialogs.Error(text);
            Leave(1);
        }

        private void Leave(int code)
        {
            if (leaving) return;
            leaving = true;
            exitCode = code;
            poll.Stop();
            icon.Visible = false;
            icon.Dispose();
            ExitThread();
        }
    }

    internal static class Modes
    {
        internal static int Stop(Installation install, bool quiet)
        {
            if (install.ReceptionState() == "call")
            {
                if (quiet) return 1; // Never ends a call without a person's choice.
                if (!SafeStop.Allowed(install)) return 1;
            }
            var log = new Log(install.LogDirectory, "action.log", false);
            var lines = new List<string>();
            int code;
            using (var process = Process.Start(install.StopCommand()))
            {
                var errors = process.StandardError.ReadToEndAsync();
                string text = process.StandardOutput.ReadToEnd() + errors.Result;
                process.WaitForExit();
                code = process.ExitCode;
                foreach (string line in text.Split('\n'))
                    if (line.Trim().Length > 0) { lines.Add(line.Trim()); log.Add(line.Trim()); }
            }
            if (!quiet)
            {
                if (code == 0) Dialogs.Info(lines.Count > 0 ? lines[lines.Count - 1] : "DenwaMateを停止しました。");
                else Dialogs.Error("停止を確認できませんでした。受付画面で通話を終えてから、もう一度実行してください。\n\nログ: " + log.FilePath);
            }
            return code;
        }

        private static int Show(ScriptWindow window, ProcessStartInfo info)
        {
            int result = 1;
            window.Done += code => result = code;
            window.FormClosed += (s, e) => Application.ExitThread();
            window.Run(info);
            Application.Run();
            return result;
        }

        // From the Start menu: the running tray does it (it can restart WSL and
        // itself); otherwise this process shows the same window.
        internal static int EnableFixedLine(Installation install)
        {
            if (TrayApp.Signal(install, "fixed")) return 0;
            var window = new ScriptWindow("固定電話の通信を許可する", "固定電話の通信の設定を確認しています...",
                new Log(install.LogDirectory, "action.log", false), false);
            int code = Show(window, install.Script("Enable-FixedLine.ps1", ""));
            if (code != 20) return code;
            ShutdownWsl();
            Dialogs.Info("WSLを再起動しました。DenwaMateを起動すると、固定電話で受けられます。");
            return 0;
        }

        internal static void ShutdownWsl()
        {
            try
            {
                using (var process = Process.Start(Hidden.StartInfo(Hidden.Wsl, "--shutdown")))
                {
                    process.StandardInput.Close();
                    process.WaitForExit(120000);
                }
            }
            catch (Exception error) { Dialogs.Error("WSLを再起動できませんでした。PCを再起動すると反映されます。\n\n" + error.Message); }
        }

        internal static int EnablePhone(Installation install)
        {
            var window = new ScriptWindow("スマホ受付を有効にする", "スマホ受付の状態を確認しています...",
                new Log(install.LogDirectory, "action.log", false), false);
            return Show(window, install.Script("Enable-PhoneReception.ps1", ""));
        }

        // The running executable cannot delete itself: continue from a temporary copy.
        internal static int Uninstall(Installation install)
        {
            if (!Dialogs.Confirm("DenwaMateをアンインストールしますか？\n\n導入先: " + install.Root + "\n履歴とAPIキーは残します。")) return 0;
            if (!SafeStop.Allowed(install)) return 1;
            string folder = Path.Combine(Path.GetTempPath(), "DenwaMate-uninstall-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(folder);
            string copy = Path.Combine(folder, "DenwaMate.exe");
            File.Copy(Application.ExecutablePath, copy);
            Process.Start(new ProcessStartInfo(copy, "--run-uninstall \"" + install.Root.TrimEnd('\\') + "\"")
            { UseShellExecute = false, WorkingDirectory = folder });
            return 0;
        }

        internal static int RunUninstall(string root)
        {
            string folder = Path.GetDirectoryName(Application.ExecutablePath);
            // Only the temporary copy made above, never an installation.
            if (!Path.GetFileName(folder).StartsWith("DenwaMate-uninstall-", StringComparison.Ordinal)) return 2;
            Environment.CurrentDirectory = folder;
            var install = Installation.Load(root);
            var log = new Log(folder, "uninstall.log", false);
            var window = new ScriptWindow("アンインストール", "DenwaMateを削除しています...", log, false);
            int result = Show(window, install.Script("Uninstall.ps1", ""));
            var cleanup = new ProcessStartInfo(Path.Combine(Hidden.System32, "cmd.exe"),
                "/d /c ping -n 3 127.0.0.1 >nul & rmdir /s /q \"" + folder + "\"")
            { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Hidden.System32 };
            if (result == 0) Process.Start(cleanup);
            return result;
        }

        // DenwaMate.cmd of an update folder: its PowerShell part checks the latest
        // release and installs it; then the installed DenwaMate is started.
        internal static int Update(string launcher)
        {
            string folder = Path.GetDirectoryName(launcher);
            bool first;
            using (var mutex = new Mutex(true, "Local\\DenwaMate-update-" + folder.ToLowerInvariant().Replace('\\', '/'), out first))
            {
                if (!first) return 0;
                string data = Path.Combine(folder, ".denwamate");
                Directory.CreateDirectory(data);
                var window = new ScriptWindow("最新版の確認", "最新版を確認しています...", new Log(data, "update.log", true), true);
                // Nothing to update: DenwaMate starts without showing this window.
                window.Routine = line => line.StartsWith("GitHubで最新版を確認しています", StringComparison.Ordinal) ||
                    (line.StartsWith("最新版 ", StringComparison.Ordinal) && line.EndsWith("が入っています。起動します。", StringComparison.Ordinal));
                var info = Hidden.StartInfo(Hidden.PowerShell, "-NoProfile -ExecutionPolicy Bypass -Command " +
                    "\"& ([ScriptBlock]::Create([IO.File]::ReadAllText($env:DENWAMATE_LAUNCHER, [Text.Encoding]::UTF8)))\"");
                info.EnvironmentVariables["DENWAMATE_LAUNCHER"] = launcher;
                int result = 1;
                window.Done += code =>
                {
                    result = code;
                    if (!window.Spoke)
                    {
                        if (code == 0) { window.Close(); return; }
                        window.Show();
                        window.Activate();
                    }
                    if (code != 0) return;
                    if (window.Warned)
                    {
                        // Starting an older version must not pass unnoticed.
                        window.Report("下の内容を確認して「閉じる」を押すと、入っている版を起動します。");
                        window.Activate();
                        return;
                    }
                    window.Report("起動します...");
                    var wait = new System.Windows.Forms.Timer { Interval = 1500 };
                    wait.Tick += (s, e) => { wait.Stop(); window.Close(); };
                    wait.Start();
                };
                window.FormClosed += (s, e) => Application.ExitThread();
                window.Run(info);
                Application.Run();
                if (result != 0) return result;
                string app = Path.Combine(data, "app");
                string tray = Path.Combine(app, "DenwaMate.exe");
                if (File.Exists(tray)) Process.Start(new ProcessStartInfo(tray) { UseShellExecute = false, WorkingDirectory = app });
                else
                {
                    // An installed version from before the tray application.
                    string old = Path.Combine(app, "DenwaMate.cmd");
                    if (!File.Exists(old)) { Dialogs.Error("導入されたDenwaMateが見つかりません。"); return 1; }
                    Process.Start(new ProcessStartInfo(old) { UseShellExecute = true, WorkingDirectory = app });
                }
                return 0;
            }
        }
    }
}