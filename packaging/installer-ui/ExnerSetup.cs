// Exner IME のインストーラーの画面。中に Inno Setup のインストーラー（Core.exe）を埋め込み、無音で動かす。
// Windows に最初から入っている .NET Framework 4.8 の csc（C# 5）でビルドする（build_installer.ps1）。
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;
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
#if UNINSTALLER
            // アンインストールの画面（ExnerUninstall.exe）。同じソースから -Uninstaller でビルドする
            var args = Environment.GetCommandLineArgs();
            var rest = new string[Math.Max(0, args.Length - 1)];
            Array.Copy(args, 1, rest, 0, rest.Length);
            int pre = Uninstall.Prepare(rest);
            if (pre >= 0) return pre;
            // 「設定 → アプリ」で 2 回押されても窓は 1 つ。2 つ目は先の窓を前に出して終わる
            var uonly = SingleInstance.Acquire("ExnerIME-Uninstall", delegate(string t) { return t == Uninstall.AppName + " のアンインストール"; });
            if (uonly == null) return 0;
            var uapp = new Application();
            uapp.ShutdownMode = ShutdownMode.OnMainWindowClose;
            var uwin = new UninstallWindow(rest);
            foreach (var a in rest)
                if (a.StartsWith("/preview:", StringComparison.OrdinalIgnoreCase)) uwin.Preview(a.Substring(9).ToLowerInvariant());
            int ucode = uapp.Run(uwin);
            GC.KeepAlive(uonly);
            return ucode;
#else
            // インストーラーを 2 つ同時に動かさない（2 回起動すると UAC も 2 回出る）。2 つ目は先の窓を前に出して終わる
            var only = SingleInstance.Acquire("ExnerIME-Setup", delegate(string t) { return t.StartsWith("Exner IME ") && t.EndsWith(" セットアップ"); });
            if (only == null) return 0;
            TempFiles.SweepOld(null);
            var app = new Application();
            app.ShutdownMode = ShutdownMode.OnMainWindowClose;
            var win = new SetupWindow();
            foreach (var a in Environment.GetCommandLineArgs())
            {
                if (a.StartsWith("/preview:", StringComparison.OrdinalIgnoreCase)) win.Preview(a.Substring(9).ToLowerInvariant());
                // 自動更新（ExnerIME.exe が新しい版を取ってきて /update で起動する）: はじめの画面を飛ばしてすぐ入れる
                if (a.Equals("/update", StringComparison.OrdinalIgnoreCase)) win.StartOnLoad();
            }
            int code = app.Run(win);
            GC.KeepAlive(only);
            return code;
#endif
        }
    }

    // 多重起動の防止。名前付きミューテックス（このサインインの中だけ）を取れなければ、先に動いている窓を前に出して null を返す
    static class SingleInstance
    {
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hWnd);
        [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        [DllImport("user32.dll")] static extern bool IsIconic(IntPtr hWnd);

        public static Mutex Acquire(string name, Func<string, bool> isOurWindow)
        {
            bool created;
            var m = new Mutex(true, @"Local\" + name, out created);
            if (created) return m;
            m.Dispose();
            int self = Process.GetCurrentProcess().Id;
            foreach (var p in Process.GetProcesses())
            {
                try
                {
                    if (p.Id == self || p.MainWindowHandle == IntPtr.Zero || !isOurWindow(p.MainWindowTitle)) continue;
                    if (IsIconic(p.MainWindowHandle)) ShowWindow(p.MainWindowHandle, 9);   // SW_RESTORE
                    SetForegroundWindow(p.MainWindowHandle);
                    break;
                }
                catch (Exception) { }
                finally { p.Dispose(); }
            }
            return null;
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

        // 丸いボタン（グラデの地に白い文字）。マウスが乗ると明るく・影が濃く、押している間は沈む（縮んで暗く）
        public static Button Pill(string text, double width = 200, double height = 40, double fontSize = 14)
        {
            var radius = new CornerRadius(height / 2);
            var grid = new FrameworkElementFactory(typeof(Grid));
            var bg = new FrameworkElementFactory(typeof(Border));
            bg.SetValue(Border.CornerRadiusProperty, radius);
            bg.SetValue(Border.BackgroundProperty, Gradient());
            grid.AppendChild(bg);
            var hi = new FrameworkElementFactory(typeof(Border), "hi");   // 明るくする白の膜
            hi.SetValue(Border.CornerRadiusProperty, radius);
            hi.SetValue(Border.BackgroundProperty, Brushes.White);
            hi.SetValue(UIElement.OpacityProperty, 0.0);
            grid.AppendChild(hi);
            var lo = new FrameworkElementFactory(typeof(Border), "lo");   // 押したときの暗い膜
            lo.SetValue(Border.CornerRadiusProperty, radius);
            lo.SetValue(Border.BackgroundProperty, Hex("#0B3B34"));
            lo.SetValue(UIElement.OpacityProperty, 0.0);
            grid.AppendChild(lo);
            var cp = new FrameworkElementFactory(typeof(ContentPresenter));
            cp.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Center);
            cp.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
            grid.AppendChild(cp);

            var template = new ControlTemplate(typeof(Button)) { VisualTree = grid };
            var over = new Trigger { Property = UIElement.IsMouseOverProperty, Value = true };
            over.Setters.Add(new Setter(UIElement.OpacityProperty, 0.14, "hi"));
            template.Triggers.Add(over);
            var pressed = new Trigger { Property = ButtonBase.IsPressedProperty, Value = true };
            pressed.Setters.Add(new Setter(UIElement.OpacityProperty, 0.0, "hi"));
            pressed.Setters.Add(new Setter(UIElement.OpacityProperty, 0.16, "lo"));
            template.Triggers.Add(pressed);

            var shadow = new DropShadowEffect { Color = C("#1E7864"), BlurRadius = 16, ShadowDepth = 5, Direction = 270, Opacity = 0.28 };
            var scale = new ScaleTransform(1, 1);
            var b = new Button
            {
                Template = template,
                Content = new TextBlock { Text = text, FontSize = fontSize, FontWeight = FontWeights.Bold, Foreground = Brushes.White, FontFamily = Font },
                Width = width, Height = height, Cursor = Cursors.Hand, HorizontalAlignment = HorizontalAlignment.Center,
                Effect = shadow, RenderTransform = scale, RenderTransformOrigin = new Point(0.5, 0.5)
            };
            Action<double, double, double, double> to = delegate(double s, double blur, double depth, double op)
            {
                var d = new Duration(TimeSpan.FromMilliseconds(110));
                scale.BeginAnimation(ScaleTransform.ScaleXProperty, new DoubleAnimation(s, d));
                scale.BeginAnimation(ScaleTransform.ScaleYProperty, new DoubleAnimation(s, d));
                shadow.BeginAnimation(DropShadowEffect.BlurRadiusProperty, new DoubleAnimation(blur, d));
                shadow.BeginAnimation(DropShadowEffect.ShadowDepthProperty, new DoubleAnimation(depth, d));
                shadow.BeginAnimation(DropShadowEffect.OpacityProperty, new DoubleAnimation(op, d));
            };
            b.MouseEnter += delegate { to(1.0, 22, 7, 0.40); };
            b.MouseLeave += delegate { to(1.0, 16, 5, 0.28); };
            b.PreviewMouseLeftButtonDown += delegate { to(0.97, 8, 2, 0.24); };
            b.PreviewMouseLeftButtonUp += delegate { to(1.0, b.IsMouseOver ? 22 : 16, b.IsMouseOver ? 7 : 5, b.IsMouseOver ? 0.40 : 0.28); };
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

    // 一時フォルダーに置いたもの（展開したインストーラー・アンインストールの画面の写し）の片付け
    static class TempFiles
    {
        // すぐ消せなければ（終わった直後でまだ開かれている・使用中）、裏の cmd で 1 分ほど消し直す。
        // 再起動時の削除の予約は管理者でないとできないので使わない
        public static void DeleteLater(string path, bool isDir)
        {
            if (string.IsNullOrEmpty(path) || path.IndexOf('"') >= 0) return;
            string del = isDir ? "rd /S /Q \"" + path + "\"" : "del /F /Q \"" + path + "\"";
            string cmd = "/S /C \"for /L %i in (1,1,60) do @if exist \"" + path + "\" (" + del + " >nul 2>&1 & ping -n 2 127.0.0.1 >nul)\"";
            try
            {
                Process.Start(new ProcessStartInfo("cmd.exe", cmd)
                { UseShellExecute = false, CreateNoWindow = true, WindowStyle = ProcessWindowStyle.Hidden, WorkingDirectory = System.IO.Path.GetTempPath() });
            }
            catch (Exception) { }
        }

        // 前の回に残ったもの（10 分より古い ExnerSetup-* と ExnerUninstall-*.exe）を消す。使用中なら残す
        public static void SweepOld(string except)
        {
            try
            {
                string tmp = System.IO.Path.GetTempPath();
                DateTime old = DateTime.Now.AddMinutes(-10);
                foreach (var d in Directory.GetDirectories(tmp, "ExnerSetup-*"))
                    if (Directory.GetLastWriteTime(d) < old)
                        try { Directory.Delete(d, true); } catch (Exception) { }
                foreach (var f in Directory.GetFiles(tmp, "ExnerUninstall-*.exe"))
                    if (!string.Equals(f, except, StringComparison.OrdinalIgnoreCase) && File.GetLastWriteTime(f) < old)
                        try { File.Delete(f); } catch (Exception) { }
            }
            catch (Exception) { }
        }
    }

    // ロード画面の動き: 同じ大きさの 3 つの円が 1 つの円の道を 120° ずつ回って席（大・中・小）を入れ替える。
    // 前に置いたガラスの板の下では、円をぼかして透けて見せる。
    class Loader : Canvas
    {
        const double W = 240, H = 200, T = 84;           // 板の一辺
        const double K = T / 200.0;                       // ロゴの作図（板 200）からの縮尺
        const double R = 88 * K, D = 150 * K, Spread = 0.13, Size = 0.3, Step = 1.8;
        // 円は大きさを固定して作り、毎こまの移動と拡大は RenderTransform で行う。
        // （以前は毎こま Width・Height・Canvas.Left/Top を書き換えていて、窓の UseLayoutRounding で
        //   位置と大きさがそれぞれ 1px 単位に丸められ、円が小刻みに震えて見えた）
        const double Base = 100;
        readonly ScaleTransform[] scales = new ScaleTransform[3];
        readonly TranslateTransform[] moves = new TranslateTransform[3];
        readonly Stopwatch clock = new Stopwatch();
        bool running;

        public Loader()
        {
            Width = W; Height = H; ClipToBounds = false;
            UseLayoutRounding = false;   // 子にも引き継がれる
            string[] cols = { Theme.Stops[0], Theme.Stops[8], Theme.Stops[4] };
            var blurLayer = new Canvas { Width = W, Height = H, Effect = new BlurEffect { Radius = 12 } };
            blurLayer.Clip = new RectangleGeometry(new Rect(W / 2 - T / 2, H / 2 - T / 2, T, T), T * 0.23, T * 0.23);
            for (int i = 0; i < 3; i++)
            {
                scales[i] = new ScaleTransform(1, 1);
                moves[i] = new TranslateTransform();
                var tg = new TransformGroup();
                tg.Children.Add(scales[i]);
                tg.Children.Add(moves[i]);
                var sharp = new Ellipse { Fill = Theme.Hex(cols[i]), Width = Base, Height = Base, RenderTransform = tg };
                var blur = new Ellipse { Fill = Theme.Hex(cols[i]), Width = Base, Height = Base, RenderTransform = tg };
                Children.Add(sharp);
                blurLayer.Children.Add(blur);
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
                scales[i].ScaleX = scales[i].ScaleY = d / Base;
                moves[i].X = x; moves[i].Y = y;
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
        readonly TextBlock runNote, startNote, doneTitle, doneNote;
        Button doneBtn, laterBtn, installBtn;
        bool restartMode;
        readonly Button close;
        double barTarget, barNow;
        bool busy, upgrade;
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
                Width = 440, MinHeight = 340, CornerRadius = new CornerRadius(12), Background = Theme.Ground, Margin = new Thickness(24),
                BorderBrush = new SolidColorBrush(Color.FromArgb(28, 0, 0, 0)), BorderThickness = new Thickness(1),
                Effect = new DropShadowEffect { BlurRadius = 30, ShadowDepth = 8, Direction = 270, Opacity = 0.22 }
            };
            var root = new Grid();
            card.Child = root;
            Content = card;
            card.MouseLeftButtonDown += delegate(object s, MouseButtonEventArgs e) { if (e.ButtonState == MouseButtonState.Pressed) DragMove(); };

            root.Children.Add(pages);
            close = Theme.Link("", Theme.Faint);
            var cross = new Canvas { Width = 11, Height = 11, Margin = new Thickness(6), Background = Brushes.Transparent };
            cross.Children.Add(new Line { X1 = 0.5, Y1 = 0.5, X2 = 10.5, Y2 = 10.5, Stroke = Hex("#8A9099"), StrokeThickness = 1.2 });
            cross.Children.Add(new Line { X1 = 10.5, Y1 = 0.5, X2 = 0.5, Y2 = 10.5, Stroke = Hex("#8A9099"), StrokeThickness = 1.2 });
            close.Content = cross;
            close.HorizontalAlignment = HorizontalAlignment.Right;
            close.VerticalAlignment = VerticalAlignment.Top;
            close.Margin = new Thickness(0, 18 - 6, 440 - 414 - 11 - 6, 0);
            close.ToolTip = "閉じる";
            close.Click += delegate { Close(); };
            root.Children.Add(close);

            // はじめ: 輪・「Exner 日本語入力」・ボタン・ライセンスと版。座標は 440×340 の窓の中の位置（組版台の「はじめ」）
            var face = new Canvas { Width = 440, Height = 340 };
            var ring = new Ellipse { Width = 124, Height = 124, StrokeThickness = 124 * 21.0 / 123, Stroke = Theme.Gradient() };
            Canvas.SetLeft(ring, 158); Canvas.SetTop(ring, 44);
            face.Children.Add(ring);
            // 文字は Logo.png（3 倍の解像度で Inter 700 と Noto Sans JP 900 を組んだ絵）から切り出す。
            // 「Exner」の右端と「日本語入力」の左端の隙間 12 の真ん中を窓の中心 x=220 に、下端を 209 にそろえる
            var logo = Theme.Png("Logo.png");
            var exner = Crop(logo, 155, 42, 234, 67);        // 下端 109 = 字の並びの線 108 + 1
            var nihongo = Crop(logo, 406, 40, 362, 73);      // 「日」の下端 111 を「Exner」の下端にそろえる（113 - 111 = 2）
            double exH = 29, exW = exH * 234 / 67;
            double jaH = 21.8, jaW = jaH * 362 / 73, jaDrop = jaH * 2 / 73;
            // 「Exner」はロゴのグラデ（135°）で塗る: 切り出した字を型（OpacityMask）にして、墨の箱いっぱいのグラデを抜く
            var exnerInk = new Rectangle { Width = exW, Height = exH, Fill = Theme.Gradient(), OpacityMask = new ImageBrush(exner) { Stretch = Stretch.Fill } };
            RenderOptions.SetBitmapScalingMode(exnerInk, BitmapScalingMode.HighQuality);
            Canvas.SetLeft(exnerInk, 220 - 6 - exW); Canvas.SetTop(exnerInk, 209 - exH + exH / 67);
            face.Children.Add(exnerInk);
            AddImage(face, nihongo, 220 + 6, 209 - jaH + jaDrop, jaW, jaH);
            installBtn = Theme.Pill("インストール", 222, 42, 14.5);
            installBtn.Click += delegate { Install(); };
            Canvas.SetLeft(installBtn, 109); Canvas.SetTop(installBtn, 231);
            face.Children.Add(installBtn);
            var footInner = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Center };
            var licBtn = Theme.Link("ライセンス", Theme.Ink);
            ((TextBlock)licBtn.Content).FontSize = 11;
            licBtn.Click += delegate { license.Visibility = Visibility.Visible; };
            footInner.Children.Add(licBtn);
            var ver = new TextBlock { Text = "v" + version, FontSize = 11, Foreground = Theme.Ink, FontFamily = new FontFamily("Segoe UI, Yu Gothic UI"), Margin = new Thickness(10, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center };
            footInner.Children.Add(ver);
            var footBox = new Grid { Width = 440 };
            footBox.Children.Add(footInner);
            Canvas.SetLeft(footBox, 0); Canvas.SetTop(footBox, 282);
            face.Children.Add(footBox);
            start.Children.Add(face);
            startNote = Theme.Label("", 11.5, Hex("#B3261E"), FontWeights.Normal);
            startNote.Margin = new Thickness(24, -18, 24, 16);
            startNote.TextWrapping = TextWrapping.Wrap;
            startNote.Visibility = Visibility.Collapsed;
            start.Children.Add(startNote);

            // インストール中: ロード画面の動き
            run.VerticalAlignment = VerticalAlignment.Center;
            loader.HorizontalAlignment = HorizontalAlignment.Center;
            run.Children.Add(loader);
            run.Children.Add(Theme.Label("インストール中", 15, Theme.Ink, FontWeights.Bold));
            var track = new Border { Width = 220, Height = 4, CornerRadius = new CornerRadius(2), Background = Hex("#E1E4E8"), Margin = new Thickness(0, 14, 0, 0), HorizontalAlignment = HorizontalAlignment.Center };
            bar.Width = 0; bar.Height = 4; bar.CornerRadius = new CornerRadius(2); bar.Background = Theme.Gradient(); bar.HorizontalAlignment = HorizontalAlignment.Left;
            track.Child = bar;
            run.Children.Add(track);
            runNote = Theme.Label("準備しています…", 11, Theme.Ink, FontWeights.Normal);
            runNote.Margin = new Thickness(0, 9, 0, 0);
            run.Children.Add(runNote);

            // 準備ができました
            done.VerticalAlignment = VerticalAlignment.Center;
            done.Margin = new Thickness(0, 0, 0, 12);   // 絵の上の空きの分、上下の余白がつり合うよう少し上げる
            restLoader.HorizontalAlignment = HorizontalAlignment.Center;
            restLoader.LayoutTransform = new ScaleTransform(0.8, 0.8);
            restLoader.Margin = new Thickness(0, -14, 0, -16);
            done.Children.Add(restLoader);
            doneTitle = Theme.Label("準備ができました", 18, Theme.Ink, FontWeights.Bold);
            done.Children.Add(doneTitle);
            doneNote = Theme.Label("Win ＋ Space で入力方法を切り替えて、\n" + AppName + " を選んでください。", 11.5, Theme.Ink, FontWeights.Normal);
            doneNote.Margin = new Thickness(0, 8, 0, 0);
            doneNote.LineHeight = 18;
            doneNote.TextWrapping = TextWrapping.Wrap;   // 長い文（再起動できなかった理由など）も途切れずに出す
            doneNote.MaxWidth = 392;
            done.Children.Add(doneNote);
            doneBtn = Theme.Pill("はじめる");
            doneBtn.Margin = new Thickness(0, 16, 0, 0);
            doneBtn.Click += delegate
            {
                if (restartMode) RestartNow();
                else { LaunchApp(); Close(); }
            };
            done.Children.Add(doneBtn);
            // 再起動が要るときだけ出す
            laterBtn = Theme.Link("あとで", Theme.Ink);
            ((TextBlock)laterBtn.Content).FontSize = 11;
            laterBtn.Margin = new Thickness(0, 12, 0, 0);
            laterBtn.Visibility = Visibility.Collapsed;
            laterBtn.Click += delegate { Close(); };
            done.Children.Add(laterBtn);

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
                Content = new TextBlock { Text = Theme.Text("License.txt"), FontSize = 11, Foreground = Theme.Ink, TextWrapping = TextWrapping.Wrap, FontFamily = new FontFamily("Consolas, Yu Gothic UI") }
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

        void SetNote(string text)
        {
            startNote.Text = text;
            startNote.Visibility = string.IsNullOrEmpty(text) ? Visibility.Collapsed : Visibility.Visible;
            if (!string.IsNullOrEmpty(text) && !busy) Show(start);   // 自動更新で UAC を断ったときなども、はじめの画面に戻す
        }

        static CroppedBitmap Crop(BitmapSource src, int x, int y, int w, int h)
        {
            var c = new CroppedBitmap(src, new Int32Rect(x, y, w, h));
            c.Freeze();
            return c;
        }

        static void AddImage(Canvas canvas, ImageSource src, double x, double y, double w, double h)
        {
            var img = new Image { Source = src, Width = w, Height = h, Stretch = Stretch.Fill, SnapsToDevicePixels = false };
            RenderOptions.SetBitmapScalingMode(img, BitmapScalingMode.HighQuality);
            Canvas.SetLeft(img, x); Canvas.SetTop(img, y);
            canvas.Children.Add(img);
        }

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

        public void StartOnLoad()
        {
            Show(run);
            ContentRendered += delegate { Install(); };
        }

        // 押したらすぐボタンを止めて「インストール中」の画面にする。中身（約 400MB）の展開は裏で行う。
        // （以前は展開が終わるまで画面が固まり、押せたように見えないので 2 回押すと UAC が 2 回出た）
        void Install()
        {
            if (busy) return;
            busy = true;
            installBtn.IsEnabled = false;
            close.Visibility = Visibility.Collapsed;
            SetNote("");
            runNote.Text = "準備しています…";
            barTarget = 0.03;
            Show(run);
            // 前の版の入力方式が入っていたら上書き。各アプリに読み込まれた古い DLL は再起動まで入れ替わらず、
            // 入力方式の一覧のアイコンなども再起動（サインインし直し）で切り替わるので、上書きでは必ず再起動を勧める
            upgrade = WasInstalled();
            var th = new Thread(delegate() { Extract(); }) { IsBackground = true };
            th.Start();
        }

        void Extract()
        {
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
                string msg = ex.Message;
                Dispatcher.Invoke(new Action(delegate { Fail("インストーラーを一時フォルダーに展開できませんでした: " + msg); }));
                return;
            }
            Dispatcher.BeginInvoke(new Action(delegate { Elevate(core, log); }));
        }

        // UAC は窓の上に出す（親の窓を渡さないと後ろに隠れることがある）
        void Elevate(string core, string log)
        {
            runNote.Text = "管理者の許可を待っています…";
            Process p;
            try
            {
                var psi = new ProcessStartInfo(core, "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /LOG=\"" + log + "\"")
                {
                    UseShellExecute = true, Verb = "runas", WorkingDirectory = workDir,
                    ErrorDialogParentHandle = new System.Windows.Interop.WindowInteropHelper(this).Handle
                };
                p = Process.Start(psi);
            }
            catch (Win32Exception ex)
            {
                Fail(ex.NativeErrorCode == 1223
                    ? "管理者の許可が必要です。もう一度お試しください。"
                    : "インストーラーを起動できませんでした: " + ex.Message);
                return;
            }
            runNote.Text = "準備しています…";
            var th = new Thread(delegate() { Watch(p, log); }) { IsBackground = true };
            th.Start();
        }

        // 始められなかった: はじめの画面に戻し、もう一度押せるようにする
        void Fail(string message)
        {
            busy = false;
            installBtn.IsEnabled = true;
            close.Visibility = Visibility.Visible;
            Cleanup(false);
            SetNote(message);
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
                    runNote.Text = reg ? "設定を構成しています…" : f > 0 ? "ファイルをコピーしています…" : "準備しています…";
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
                // インストールの初めに ExnerIME.exe を止めているので、すぐ起動し直す(再起動を待たずに日本語入力が使える)
                LaunchApp();
                if (needRestart || upgrade) ShowRestart();
                Show(done);
                Cleanup(false);
            }
            else
            {
                installBtn.IsEnabled = true;
                Show(start);
                SetNote("インストールできませんでした（コード " + code + "）。記録: " + log);
                Cleanup(true);
            }
        }

        // 上書きのときと、Inno が再起動が要ると判断したとき(日本語入力は再起動しなくても使える)
        void ShowRestart()
        {
            restartMode = true;
            doneTitle.Text = "インストールが完了しました";
            doneNote.Text = "パソコンを再起動すると新しいバージョンに切り替わります。";
            ((TextBlock)doneBtn.Content).Text = "今すぐ再起動";
            laterBtn.Visibility = Visibility.Visible;
        }

        void RestartNow()
        {
            try
            {
                Process.Start(new ProcessStartInfo("shutdown.exe", "/r /t 0") { UseShellExecute = false, CreateNoWindow = true });
                Close();
            }
            catch (Exception ex)
            {
                doneNote.Text = "再起動できませんでした: " + ex.Message;
            }
        }

        // 画面の確認用: ExnerSetup.exe /preview:done または /preview:restart で、インストールせずにその画面を出す
        public void Preview(string page)
        {
            if (page == "restart") ShowRestart();
            if (page == "done" || page == "restart") { barTarget = 1; Show(done); }
            else if (page == "run") Show(run);
        }

        static bool WasInstalled()
        {
            try
            {
                using (var hk = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
                {
                    using (var k = hk.OpenSubKey(@"Software\ExnerIME"))
                        if (k != null && k.GetValue("InstallDir") != null) return true;
                    using (var k = hk.OpenSubKey(@"SOFTWARE\Microsoft\CTF\TIP\{E65CA52F-D7D2-40B8-ABA6-A7FE331EF14B}"))
                        if (k != null) return true;
                }
            }
            catch (Exception) { }
            return false;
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
            // Inno が終わった直後は core.exe がまだ開かれていて消せないことがある（以前はそのまま 167MB が残っていた）
            bool left = false;
            try
            {
                foreach (var f in Directory.GetFiles(workDir))
                    if (!(keepLog && f.EndsWith(".log")))
                        try { File.Delete(f); } catch (Exception) { left = true; }
                if (!keepLog) Directory.Delete(workDir, true);
            }
            catch (Exception) { left = true; }
            if (left)
            {
                if (keepLog)
                {
                    foreach (var f in Directory.GetFiles(workDir))
                        if (!f.EndsWith(".log")) TempFiles.DeleteLater(f, false);
                }
                else TempFiles.DeleteLater(workDir, true);
            }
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
