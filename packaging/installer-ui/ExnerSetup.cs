// Exner IME のインストーラーの画面。中に Inno Setup のインストーラー（Core.exe）を埋め込み、無音で動かす。
// Windows に最初から入っている .NET Framework 4.8 の csc（C# 5）でビルドする（build_installer.ps1）。
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Effects;
using System.Windows.Media.Imaging;
using System.Windows.Shapes;
using Microsoft.Win32;

namespace ExnerSetup
{
    static class Program
    {
        [STAThread]
        static int Main()
        {
            var app = new Application();
            app.ShutdownMode = ShutdownMode.OnMainWindowClose;
            return app.Run(new SetupWindow());
        }
    }

    static class Theme
    {
        // ロゴの色 2（OKLCH の規則から導いた 9 色、135°）
        public static readonly string[] Stops = { "#90BC3D", "#69C13C", "#40C05B", "#3FBA7C", "#3EB48E", "#3CAE99", "#3AA8A0", "#38A3A7", "#379DAD" };
        public static readonly FontFamily Font = new FontFamily("Yu Gothic UI, Meiryo UI, Segoe UI");
        public static readonly Brush Ink = Hex("#16181D");
        public static readonly Brush Sub = Hex("#5A606B");
        public static readonly Brush Faint = Hex("#7A808A");
        public static readonly Brush Ground = Hex("#F4F5F7");

        public static SolidColorBrush Hex(string s)
        {
            var b = new SolidColorBrush((Color)ColorConverter.ConvertFromString(s));
            b.Freeze();
            return b;
        }

        public static Color C(string s) { return (Color)ColorConverter.ConvertFromString(s); }

        public static LinearGradientBrush Gradient()
        {
            var g = new LinearGradientBrush { StartPoint = new Point(0, 0), EndPoint = new Point(1, 1) };
            for (int i = 0; i < Stops.Length; i++) g.GradientStops.Add(new GradientStop(C(Stops[i]), i / 8.0));
            g.Freeze();
            return g;
        }

        public static BitmapImage Png(string name)
        {
            var bmp = new BitmapImage();
            bmp.BeginInit();
            bmp.StreamSource = Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
            bmp.CacheOption = BitmapCacheOption.OnLoad;
            bmp.EndInit();
            bmp.Freeze();
            return bmp;
        }

        public static string Text(string name)
        {
            using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
            using (var r = new StreamReader(s, Encoding.UTF8)) return r.ReadToEnd();
        }

        public static TextBlock Label(string text, double size, Brush color, FontWeight weight)
        {
            return new TextBlock { Text = text, FontSize = size, Foreground = color, FontWeight = weight, FontFamily = Font,
                                   HorizontalAlignment = HorizontalAlignment.Center, TextAlignment = TextAlignment.Center };
        }

        // 丸いボタン（グラデの地に白い文字）
        public static Button Pill(string text)
        {
            var border = new FrameworkElementFactory(typeof(Border));
            border.SetValue(Border.CornerRadiusProperty, new CornerRadius(20));
            border.SetValue(Border.BackgroundProperty, Gradient());
            var cp = new FrameworkElementFactory(typeof(ContentPresenter));
            cp.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Center);
            cp.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
            border.AppendChild(cp);
            var b = new Button
            {
                Template = new ControlTemplate(typeof(Button)) { VisualTree = border },
                Content = new TextBlock { Text = text, FontSize = 14, FontWeight = FontWeights.Bold, Foreground = Brushes.White, FontFamily = Font },
                Width = 200, Height = 40, Cursor = Cursors.Hand, HorizontalAlignment = HorizontalAlignment.Center,
                Effect = new DropShadowEffect { Color = C("#1E7864"), BlurRadius = 16, ShadowDepth = 5, Direction = 270, Opacity = 0.28 }
            };
            b.MouseEnter += delegate { b.Opacity = 0.92; };
            b.MouseLeave += delegate { b.Opacity = 1; };
            return b;
        }

        // 文字だけのボタン（下線つき）
        public static Button Link(string text, Brush color)
        {
            var cp = new FrameworkElementFactory(typeof(ContentPresenter));
            var b = new Button
            {
                Template = new ControlTemplate(typeof(Button)) { VisualTree = cp },
                Content = new TextBlock { Text = text, FontSize = 11.5, Foreground = color, FontFamily = Font, TextDecorations = TextDecorations.Underline },
                Cursor = Cursors.Hand, HorizontalAlignment = HorizontalAlignment.Center, Background = Brushes.Transparent
            };
            return b;
        }
    }

    // ロード画面の動き: 同じ大きさの 3 つの円が 1 つの円の道を 120° ずつ回って席（大・中・小）を入れ替える。
    // 前に置いたガラスの板の下では、円をぼかして透けて見せる。
    class Loader : Canvas
    {
        const double W = 240, H = 200, T = 84;           // 板の一辺
        const double K = T / 200.0;                       // ロゴの作図（板 200）からの縮尺
        const double R = 88 * K, D = 150 * K, Spread = 0.13, Size = 0.3, Step = 1.8;
        readonly Ellipse[] sharp = new Ellipse[3], blur = new Ellipse[3];
        readonly Stopwatch clock = new Stopwatch();
        bool running;

        public Loader()
        {
            Width = W; Height = H; ClipToBounds = false;
            string[] cols = { Theme.Stops[0], Theme.Stops[8], Theme.Stops[4] };
            var blurLayer = new Canvas { Width = W, Height = H, Effect = new BlurEffect { Radius = 12 } };
            blurLayer.Clip = new RectangleGeometry(new Rect(W / 2 - T / 2, H / 2 - T / 2, T, T), T * 0.23, T * 0.23);
            for (int i = 0; i < 3; i++)
            {
                sharp[i] = new Ellipse { Fill = Theme.Hex(cols[i]) };
                blur[i] = new Ellipse { Fill = Theme.Hex(cols[i]) };
                Children.Add(sharp[i]);
                blurLayer.Children.Add(blur[i]);
            }
            Children.Add(blurLayer);
            // ガラスの板（色 2 のグラデ 72%・縁の光・輪）。png は周りに 40px の余白つき、3 倍の解像度
            var tile = new Image { Source = Theme.Png("Tile.png"), Width = 164, Height = 169, Stretch = Stretch.Fill };
            SetLeft(tile, W / 2 - T / 2 - 40);
            SetTop(tile, H / 2 - T / 2 - 40);
            Children.Add(tile);
            Place(0);
        }

        public void Start()
        {
            if (running) return;
            running = true;
            clock.Start();
            CompositionTarget.Rendering += OnFrame;
        }

        public void Stop()
        {
            if (!running) return;
            running = false;
            CompositionTarget.Rendering -= OnFrame;
            clock.Reset();
            Place(0);
        }

        void OnFrame(object sender, EventArgs e)
        {
            double s = clock.Elapsed.TotalSeconds / Step;
            double n = Math.Floor(s);
            Place(n * 120 + 120 * Ease(s - n));
        }

        void Place(double t)
        {
            for (int i = 0; i < 3; i++)
            {
                double ang = Rad(t + i * 120 - 135);
                double r = R * (1 + Spread * Math.Sin(Rad(2 * t + i * 77)));
                double d = D * (1 + Size * Math.Cos(ang + Rad(105)));
                double x = W / 2 + Math.Cos(ang) * r - d / 2, y = H / 2 + Math.Sin(ang) * r - d / 2;
                foreach (var el in new[] { sharp[i], blur[i] })
                {
                    el.Width = d; el.Height = d;
                    SetLeft(el, x); SetTop(el, y);
                }
            }
        }

        static double Rad(double deg) { return deg * Math.PI / 180; }

        // cubic-bezier(.5,.15,.5,.85)
        static double Ease(double x)
        {
            const double x1 = 0.5, y1 = 0.15, x2 = 0.5, y2 = 0.85;
            double lo = 0, hi = 1, u = x;
            for (int k = 0; k < 30; k++)
            {
                u = (lo + hi) / 2;
                double bx = 3 * (1 - u) * (1 - u) * u * x1 + 3 * (1 - u) * u * u * x2 + u * u * u;
                if (bx < x) lo = u; else hi = u;
            }
            return 3 * (1 - u) * (1 - u) * u * y1 + 3 * (1 - u) * u * u * y2 + u * u * u;
        }
    }

    class SetupWindow : Window
    {
        const string AppName = "Exner IME";
        readonly string version;
        readonly int fileCount;
        readonly Grid pages = new Grid();
        readonly StackPanel start = new StackPanel(), run = new StackPanel(), done = new StackPanel();
        readonly Grid license = new Grid();
        readonly Loader loader = new Loader(), restLoader = new Loader();
        readonly Border bar = new Border();
        readonly TextBlock runNote, startNote, doneNote;
        readonly Button close;
        double barTarget, barNow;
        bool busy;
        string workDir;

        public SetupWindow()
        {
            var info = Theme.Text("Info.txt").Split('\n');
            version = info[0].Trim();
            fileCount = int.Parse(info[1].Trim());

            Title = AppName + " " + version + " セットアップ";
            WindowStyle = WindowStyle.None;
            AllowsTransparency = true;
            Background = Brushes.Transparent;
            ResizeMode = ResizeMode.NoResize;
            SizeToContent = SizeToContent.WidthAndHeight;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            FontFamily = Theme.Font;
            UseLayoutRounding = true;
            TextOptions.SetTextFormattingMode(this, TextFormattingMode.Display);

            var card = new Border
            {
                Width = 440, Height = 340, CornerRadius = new CornerRadius(12), Background = Theme.Ground, Margin = new Thickness(24),
                BorderBrush = new SolidColorBrush(Color.FromArgb(28, 0, 0, 0)), BorderThickness = new Thickness(1),
                Effect = new DropShadowEffect { BlurRadius = 30, ShadowDepth = 8, Direction = 270, Opacity = 0.22 }
            };
            var root = new Grid();
            card.Child = root;
            Content = card;
            card.MouseLeftButtonDown += delegate(object s, MouseButtonEventArgs e) { if (e.ButtonState == MouseButtonState.Pressed) DragMove(); };

            root.Children.Add(pages);
            close = Theme.Link("✕", Theme.Faint);
            ((TextBlock)close.Content).TextDecorations = null;
            ((TextBlock)close.Content).FontSize = 13;
            close.HorizontalAlignment = HorizontalAlignment.Right;
            close.VerticalAlignment = VerticalAlignment.Top;
            close.Margin = new Thickness(0, 10, 16, 0);
            close.ToolTip = "閉じる";
            close.Click += delegate { Close(); };
            root.Children.Add(close);

            // はじめ: ロゴとボタン 1 つだけ
            start.VerticalAlignment = VerticalAlignment.Center;
            start.Children.Add(new Image { Source = Theme.Png("Logo.png"), Width = 260, Height = 49, Stretch = Stretch.Fill, HorizontalAlignment = HorizontalAlignment.Center });
            var installBtn = Theme.Pill("インストール");
            installBtn.Margin = new Thickness(0, 40, 0, 0);
            installBtn.Click += delegate { Install(); };
            start.Children.Add(installBtn);
            var licBtn = Theme.Link("ライセンス", Theme.Faint);
            licBtn.Margin = new Thickness(0, 16, 0, 0);
            licBtn.Click += delegate { license.Visibility = Visibility.Visible; };
            start.Children.Add(licBtn);
            startNote = Theme.Label("", 11.5, Hex("#B3261E"), FontWeights.Normal);
            startNote.Margin = new Thickness(24, 14, 24, 0);
            startNote.TextWrapping = TextWrapping.Wrap;
            start.Children.Add(startNote);
            start.Children.Add(Theme.Label(version, 10.5, Theme.Faint, FontWeights.Normal));
            ((TextBlock)start.Children[start.Children.Count - 1]).Margin = new Thickness(0, 6, 0, 0);

            // インストール中: ロード画面の動き
            run.VerticalAlignment = VerticalAlignment.Center;
            loader.HorizontalAlignment = HorizontalAlignment.Center;
            run.Children.Add(loader);
            run.Children.Add(Theme.Label("インストールしています", 15, Theme.Ink, FontWeights.Bold));
            var track = new Border { Width = 220, Height = 4, CornerRadius = new CornerRadius(2), Background = Hex("#E1E4E8"), Margin = new Thickness(0, 14, 0, 0), HorizontalAlignment = HorizontalAlignment.Center };
            bar.Width = 0; bar.Height = 4; bar.CornerRadius = new CornerRadius(2); bar.Background = Theme.Gradient(); bar.HorizontalAlignment = HorizontalAlignment.Left;
            track.Child = bar;
            run.Children.Add(track);
            runNote = Theme.Label("準備しています", 11, Theme.Faint, FontWeights.Normal);
            runNote.Margin = new Thickness(0, 9, 0, 0);
            run.Children.Add(runNote);

            // 準備ができました
            done.VerticalAlignment = VerticalAlignment.Center;
            restLoader.HorizontalAlignment = HorizontalAlignment.Center;
            restLoader.Margin = new Thickness(0, -10, 0, -14);
            done.Children.Add(restLoader);
            done.Children.Add(Theme.Label("準備ができました", 18, Theme.Ink, FontWeights.Bold));
            doneNote = Theme.Label("Win ＋ Space で入力方法を切り替えて、\n" + AppName + " を選んでください。", 11.5, Theme.Sub, FontWeights.Normal);
            doneNote.Margin = new Thickness(0, 10, 0, 0);
            doneNote.LineHeight = 19;
            done.Children.Add(doneNote);
            var startBtn = Theme.Pill("はじめる");
            startBtn.Margin = new Thickness(0, 20, 0, 0);
            startBtn.Click += delegate { LaunchApp(); Close(); };
            done.Children.Add(startBtn);

            // ライセンスの全文（はじめの画面の上に重ねる）
            license.Background = Theme.Ground;
            license.Visibility = Visibility.Collapsed;
            license.Margin = new Thickness(0, 0, 0, 0);
            var lic = new DockPanel { Margin = new Thickness(24, 34, 24, 18) };
            var licClose = Theme.Pill("閉じる");
            licClose.Width = 140; licClose.Height = 34;
            licClose.Margin = new Thickness(0, 12, 0, 0);
            licClose.Click += delegate { license.Visibility = Visibility.Collapsed; };
            DockPanel.SetDock(licClose, Dock.Bottom);
            lic.Children.Add(licClose);
            lic.Children.Add(new ScrollViewer
            {
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                Content = new TextBlock { Text = Theme.Text("License.txt"), FontSize = 11, Foreground = Theme.Sub, TextWrapping = TextWrapping.Wrap, FontFamily = new FontFamily("Consolas, Yu Gothic UI") }
            });
            license.Children.Add(lic);

            pages.Children.Add(start);
            pages.Children.Add(run);
            pages.Children.Add(done);
            pages.Children.Add(license);
            Show(start);

            CompositionTarget.Rendering += delegate
            {
                barNow += (barTarget - barNow) * 0.08;
                bar.Width = 220 * barNow;
            };
            Closing += OnClosing;
        }

        static SolidColorBrush Hex(string s) { return Theme.Hex(s); }

        void Show(UIElement page)
        {
            foreach (UIElement p in new UIElement[] { start, run, done }) p.Visibility = p == page ? Visibility.Visible : Visibility.Collapsed;
            if (page == run) loader.Start(); else loader.Stop();
        }

        void OnClosing(object sender, CancelEventArgs e)
        {
            if (busy) { e.Cancel = true; return; }
            Cleanup(false);
        }

        void Install()
        {
            startNote.Text = "";
            string core, log;
            try
            {
                workDir = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "ExnerSetup-" + Guid.NewGuid().ToString("N").Substring(0, 8));
                Directory.CreateDirectory(workDir);
                core = System.IO.Path.Combine(workDir, "exner-ime-" + version + "-core.exe");
                log = System.IO.Path.Combine(workDir, "setup.log");
                using (var src = Assembly.GetExecutingAssembly().GetManifestResourceStream("Core.exe"))
                using (var dst = File.Create(core)) src.CopyTo(dst);
            }
            catch (Exception ex)
            {
                startNote.Text = "インストーラーを一時フォルダーに展開できませんでした: " + ex.Message;
                return;
            }

            Process p;
            try
            {
                var psi = new ProcessStartInfo(core, "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /LOG=\"" + log + "\"")
                {
                    UseShellExecute = true, Verb = "runas", WorkingDirectory = workDir
                };
                p = Process.Start(psi);
            }
            catch (Win32Exception ex)
            {
                startNote.Text = ex.NativeErrorCode == 1223
                    ? "インストールには管理者の許可が必要です。もう一度「インストール」を押してください。"
                    : "インストーラーを起動できませんでした: " + ex.Message;
                Cleanup(false);
                return;
            }

            busy = true;
            close.Visibility = Visibility.Collapsed;
            barTarget = 0.03;
            Show(run);
            var th = new Thread(delegate() { Watch(p, log); }) { IsBackground = true };
            th.Start();
        }

        // Inno の記録を読んで、置いたファイルの数から進み具合を出す
        void Watch(Process p, string log)
        {
            int files = 0;
            bool registering = false, restart = false;
            while (true)
            {
                bool exited = p.WaitForExit(200);
                string text = ReadShared(log);
                if (text != null)
                {
                    files = Count(text, "Dest filename:");
                    registering = text.Contains("-- Run entry --");
                    restart = text.Contains("Need to restart Windows? Yes");
                }
                int f = files;
                bool reg = registering;
                Dispatcher.Invoke(new Action(delegate
                {
                    barTarget = Math.Min(0.95, Math.Max(0.03, (double)f / Math.Max(1, fileCount) * 0.9 + (reg ? 0.05 : 0)));
                    runNote.Text = reg ? "入力方式を登録しています" : f > 0 ? "ファイルを置いています" : "準備しています";
                }));
                if (exited) break;
            }
            int code = p.ExitCode;
            bool needRestart = restart;
            Dispatcher.Invoke(new Action(delegate { Finish(code, needRestart, log); }));
        }

        void Finish(int code, bool needRestart, string log)
        {
            busy = false;
            close.Visibility = Visibility.Visible;
            if (code == 0)
            {
                barTarget = 1;
                if (needRestart) doneNote.Text += "\n一部はパソコンを再起動したあとに切り替わります。";
                Show(done);
                Cleanup(false);
            }
            else
            {
                Show(start);
                startNote.Text = "インストールできませんでした（コード " + code + "）。記録: " + log;
                Cleanup(true);
            }
        }

        void LaunchApp()
        {
            try
            {
                using (var hk = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
                using (var k = hk.OpenSubKey(@"Software\ExnerIME"))
                {
                    var dir = k == null ? null : k.GetValue("InstallDir") as string;
                    if (dir != null) Process.Start(new ProcessStartInfo(System.IO.Path.Combine(dir, "ExnerIME.exe")) { UseShellExecute = true, WorkingDirectory = dir });
                }
            }
            catch (Exception) { }
        }

        void Cleanup(bool keepLog)
        {
            if (workDir == null) return;
            try
            {
                foreach (var f in Directory.GetFiles(workDir))
                    if (!(keepLog && f.EndsWith(".log"))) File.Delete(f);
                if (!keepLog) Directory.Delete(workDir, true);
            }
            catch (Exception) { }
            if (!keepLog) workDir = null;
        }

        static string ReadShared(string path)
        {
            try
            {
                if (!File.Exists(path)) return null;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var r = new StreamReader(fs, Encoding.Default)) return r.ReadToEnd();
            }
            catch (IOException) { return null; }
        }

        static int Count(string text, string word)
        {
            int n = 0, i = 0;
            while ((i = text.IndexOf(word, i, StringComparison.Ordinal)) >= 0) { n++; i += word.Length; }
            return n;
        }
    }
}
