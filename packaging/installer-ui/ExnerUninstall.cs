// Exner IME のアンインストールの画面。インストーラーと同じ見た目の窓で、裏で Inno の unins000.exe を無音で動かす。
// 「設定 → アプリ」から呼ばれる（Inno の UninstallString をこの exe に向けている）。
// 本人のデータ（%LOCALAPPDATA%・%APPDATA% の Exner IME）は、昇格していないこの窓が本人として消す。
// ビルドは build_installer.ps1 -Uninstaller（ExnerSetup.cs の Theme・Loader を使う）。
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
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
    static class Uninstall
    {
        public const string AppName = "Exner IME";
        public const string KeepFile = "user_words.json";   // 「ユーザー辞書を残す」で残すファイル

        // 本人のデータを消す。keepDict なら roaming の user_words.json だけ残す。消せなかったものの数を返す
        public static int DeleteUserData(string local, string roaming, bool keepDict)
        {
            int failed = 0;
            failed += DeleteTree(local, null);
            failed += DeleteTree(roaming, keepDict ? KeepFile : null);
            return failed;
        }

        // dir を中身ごと消す。keep があれば dir 直下のその名前のファイルだけ残す（dir も残る）
        static int DeleteTree(string dir, string keep)
        {
            if (string.IsNullOrEmpty(dir) || !Directory.Exists(dir)) return 0;
            int failed = 0;
            foreach (var f in Directory.GetFiles(dir))
            {
                if (keep != null && string.Equals(System.IO.Path.GetFileName(f), keep, StringComparison.OrdinalIgnoreCase)) continue;
                if (!Retry(delegate { File.SetAttributes(f, FileAttributes.Normal); File.Delete(f); })) failed++;
            }
            foreach (var d in Directory.GetDirectories(dir))
            {
                failed += DeleteTree(d, null);
                if (Directory.Exists(d) && !Retry(delegate { Directory.Delete(d, true); })) failed++;
            }
            bool keptSomething = keep != null && File.Exists(System.IO.Path.Combine(dir, keep));
            if (!keptSomething && !Retry(delegate { Directory.Delete(dir, true); })) failed++;
            return failed;
        }

        static bool Retry(Action a)
        {
            for (int i = 0; i < 5; i++)
            {
                try { a(); return true; }
                catch (DirectoryNotFoundException) { return true; }
                catch (FileNotFoundException) { return true; }
                catch (Exception) { Thread.Sleep(200); }
            }
            return false;
        }

        public static string LocalDir() { return System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), AppName); }
        public static string RoamingDir() { return System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), AppName); }

        // 引数の扱い。0 以外を返したらそこで終わる（-1 は続けて窓を出す）
        public static int Prepare(string[] args)
        {
            string appDir = null;
            bool fromTemp = false, preview = false;
            foreach (var a in args)
            {
                if (a.StartsWith("/test-delete:", StringComparison.OrdinalIgnoreCase))
                {
                    // 確かめ用: /test-delete:<local>|<roaming>|<1 なら辞書を残す>
                    var p = a.Substring(13).Split('|');
                    return DeleteUserData(p[0], p[1], p.Length > 2 && p[2] == "1");
                }
                if (a.StartsWith("/app:", StringComparison.OrdinalIgnoreCase)) appDir = a.Substring(5).Trim('"');
                if (a.Equals("/fromtemp", StringComparison.OrdinalIgnoreCase)) fromTemp = true;
                if (a.StartsWith("/preview:", StringComparison.OrdinalIgnoreCase)) preview = true;
            }
            string self = Process.GetCurrentProcess().MainModule.FileName;
            string selfDir = System.IO.Path.GetDirectoryName(self);
            if (!preview) TempFiles.SweepOld(self);
            // インストール先から起動されたら、一時フォルダーに写して起動し直す（自分のいるフォルダーを消せるように）
            if (!fromTemp && !preview && File.Exists(System.IO.Path.Combine(selfDir, "unins000.exe")))
            {
                try
                {
                    string tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "ExnerUninstall-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".exe");
                    File.Copy(self, tmp);
                    Process.Start(new ProcessStartInfo(tmp, "/fromtemp \"/app:" + selfDir + "\"") { UseShellExecute = false });
                    return 0;
                }
                catch (Exception) { appDir = selfDir; }
            }
            return -1;
        }
    }

    class UninstallWindow : Window
    {
        const string AppName = Uninstall.AppName;
        readonly string appDir, localDir, roamingDir, self;
        readonly bool fromTemp;
        readonly StackPanel run = new StackPanel(), done = new StackPanel();
        readonly Canvas start = new Canvas { Width = 440, Height = 340 };
        readonly Loader loader = new Loader();
        readonly TextBlock note, runNote, doneNote;
        readonly CheckBox keepDict;
        readonly Button close, go;
        bool busy;

        public UninstallWindow(string[] args)
        {
            foreach (var a in args)
            {
                if (a.StartsWith("/app:", StringComparison.OrdinalIgnoreCase)) appDir = a.Substring(5).Trim('"');
                if (a.Equals("/fromtemp", StringComparison.OrdinalIgnoreCase)) fromTemp = true;
            }
            self = Process.GetCurrentProcess().MainModule.FileName;
            if (appDir == null) appDir = FindAppDir();
            // 本人の場所は、昇格する前のこの窓で取っておく
            localDir = Uninstall.LocalDir();
            roamingDir = Uninstall.RoamingDir();

            Title = AppName + " のアンインストール";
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

            // はじめ: 輪・「Exner 日本語入力」・説明・チェック・ボタン・キャンセル（440×340 の中の位置）
            var ring = new Ellipse { Width = 96, Height = 96, StrokeThickness = 96 * 21.0 / 123, Stroke = Theme.Gradient() };
            Canvas.SetLeft(ring, 172); Canvas.SetTop(ring, 34);
            start.Children.Add(ring);
            var logo = Theme.Png("Logo.png");
            var exner = new CroppedBitmap(logo, new Int32Rect(155, 42, 234, 67));
            var nihongo = new CroppedBitmap(logo, new Int32Rect(406, 40, 362, 73));
            double exH = 24, exW = exH * 234 / 67, jaH = 18, jaW = jaH * 362 / 73, base_ = 166;
            var exnerInk = new Rectangle { Width = exW, Height = exH, Fill = Theme.Gradient(), OpacityMask = new ImageBrush(exner) { Stretch = Stretch.Fill } };
            RenderOptions.SetBitmapScalingMode(exnerInk, BitmapScalingMode.HighQuality);
            Canvas.SetLeft(exnerInk, 220 - 5 - exW); Canvas.SetTop(exnerInk, base_ - exH + exH / 67);
            start.Children.Add(exnerInk);
            var ja = new Image { Source = nihongo, Width = jaW, Height = jaH, Stretch = Stretch.Fill };
            RenderOptions.SetBitmapScalingMode(ja, BitmapScalingMode.HighQuality);
            Canvas.SetLeft(ja, 220 + 5); Canvas.SetTop(ja, base_ - jaH + jaH * 5 / 73);
            start.Children.Add(ja);

            note = Theme.Label(AppName + " と、モデル・設定・覚えた変換をこのパソコンから削除します。", 11.5, Theme.Ink, FontWeights.Normal);
            note.TextWrapping = TextWrapping.Wrap;
            note.Width = 392;
            Canvas.SetLeft(note, 24); Canvas.SetTop(note, 184);
            start.Children.Add(note);

            keepDict = new CheckBox
            {
                Content = new TextBlock { Text = "ユーザー辞書を残す", FontSize = 11.5, Foreground = Theme.Ink },
                IsChecked = false, VerticalContentAlignment = VerticalAlignment.Center, Cursor = Cursors.Hand
            };
            var keepBox = new Grid { Width = 440 };
            keepDict.HorizontalAlignment = HorizontalAlignment.Center;
            keepBox.Children.Add(keepDict);
            Canvas.SetLeft(keepBox, 0); Canvas.SetTop(keepBox, 212);
            start.Children.Add(keepBox);

            go = Theme.Pill("アンインストール", 222, 42, 14.5);
            go.Click += delegate { Begin(); };
            Canvas.SetLeft(go, 109); Canvas.SetTop(go, 242);
            start.Children.Add(go);

            var cancel = Theme.Link("キャンセル", Theme.Ink);
            ((TextBlock)cancel.Content).FontSize = 11;
            cancel.Click += delegate { Close(); };
            var cancelBox = new Grid { Width = 440 };
            cancel.HorizontalAlignment = HorizontalAlignment.Center;
            cancelBox.Children.Add(cancel);
            Canvas.SetLeft(cancelBox, 0); Canvas.SetTop(cancelBox, 296);
            start.Children.Add(cancelBox);

            // アンインストール中
            run.VerticalAlignment = VerticalAlignment.Center;
            loader.HorizontalAlignment = HorizontalAlignment.Center;
            run.Children.Add(loader);
            run.Children.Add(Theme.Label("アンインストール中", 15, Theme.Ink, FontWeights.Bold));
            runNote = Theme.Label("準備しています…", 11, Theme.Ink, FontWeights.Normal);
            runNote.Margin = new Thickness(0, 12, 0, 0);
            run.Children.Add(runNote);

            // 完了
            done.VerticalAlignment = VerticalAlignment.Center;
            done.Children.Add(Theme.Label("アンインストールが完了しました", 18, Theme.Ink, FontWeights.Bold));
            // あいさつ文は出さない。残した辞書の場所や、消せなかったものがあるときだけ出す
            doneNote = Theme.Label("", 11.5, Theme.Ink, FontWeights.Normal);
            doneNote.Visibility = Visibility.Collapsed;
            doneNote.Margin = new Thickness(24, 10, 24, 0);
            doneNote.TextWrapping = TextWrapping.Wrap;
            done.Children.Add(doneNote);
            var closeBtn = Theme.Pill("閉じる");
            closeBtn.Margin = new Thickness(0, 22, 0, 0);
            closeBtn.Click += delegate { Close(); };
            done.Children.Add(closeBtn);

            root.Children.Add(start);
            root.Children.Add(run);
            root.Children.Add(done);

            close = Theme.Link("", Theme.Faint);
            var cross = new Canvas { Width = 11, Height = 11, Margin = new Thickness(6), Background = Brushes.Transparent };
            cross.Children.Add(new Line { X1 = 0.5, Y1 = 0.5, X2 = 10.5, Y2 = 10.5, Stroke = Theme.Hex("#8A9099"), StrokeThickness = 1.2 });
            cross.Children.Add(new Line { X1 = 10.5, Y1 = 0.5, X2 = 0.5, Y2 = 10.5, Stroke = Theme.Hex("#8A9099"), StrokeThickness = 1.2 });
            close.Content = cross;
            close.HorizontalAlignment = HorizontalAlignment.Right;
            close.VerticalAlignment = VerticalAlignment.Top;
            close.Margin = new Thickness(0, 18 - 6, 440 - 414 - 11 - 6, 0);
            close.ToolTip = "閉じる";
            close.Click += delegate { Close(); };
            root.Children.Add(close);

            Show(start);
            Closing += delegate(object s, CancelEventArgs e) { if (busy) e.Cancel = true; };
            Closed += delegate { DeleteSelfLater(); };
        }

        void Show(UIElement page)
        {
            foreach (UIElement p in new UIElement[] { start, run, done }) p.Visibility = p == page ? Visibility.Visible : Visibility.Collapsed;
            if (page == run) loader.Start(); else loader.Stop();
        }

        void SetError(string text)
        {
            note.Text = text;
            note.Foreground = Theme.Hex("#B3261E");
        }

        public void Preview(string page)
        {
            if (page == "uninstall-run") Show(run);
            else if (page == "uninstall-done") Show(done);
        }

        static string FindAppDir()
        {
            try
            {
                using (var hk = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
                using (var k = hk.OpenSubKey(@"Software\ExnerIME"))
                {
                    var dir = k == null ? null : k.GetValue("InstallDir") as string;
                    if (dir == null) return null;
                    // 1.0.0 からは InstallDir が {app}\版-日時 を指す
                    if (!File.Exists(System.IO.Path.Combine(dir, "unins000.exe"))) dir = System.IO.Path.GetDirectoryName(dir.TrimEnd('\\'));
                    return dir;
                }
            }
            catch (Exception) { return null; }
        }

        static string InstallDir()
        {
            try
            {
                using (var hk = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
                using (var k = hk.OpenSubKey(@"Software\ExnerIME"))
                    return k == null ? null : k.GetValue("InstallDir") as string;
            }
            catch (Exception) { return null; }
        }

        // 押したらすぐボタンを止める。終わるか、失敗・UAC を断って戻るまで、もう一度は始めない
        void Begin()
        {
            if (busy) return;
            string uninstaller = appDir == null ? null : System.IO.Path.Combine(appDir, "unins000.exe");
            if (uninstaller == null || !File.Exists(uninstaller))
            {
                SetError("アンインストーラーが見つかりませんでした。");
                return;
            }
            bool keep = keepDict.IsChecked == true;
            busy = true;
            go.IsEnabled = false;
            close.Visibility = Visibility.Collapsed;
            Show(run);
            var th = new Thread(delegate() { Work(uninstaller, keep); }) { IsBackground = true };
            th.Start();
        }

        void Say(string text) { Dispatcher.Invoke(new Action(delegate { runNote.Text = text; })); }

        void Work(string uninstaller, bool keep)
        {
            // 1. 本人として: アプリを止め、キーボード一覧とログイン時の起動から外す
            Say("準備しています…");
            foreach (var p in Process.GetProcessesByName("ExnerIME"))
                try { p.Kill(); p.WaitForExit(3000); } catch (Exception) { }
            string inst = InstallDir();
            if (inst != null && File.Exists(System.IO.Path.Combine(inst, "ExnerIME.exe")))
                try
                {
                    var u = Process.Start(new ProcessStartInfo(System.IO.Path.Combine(inst, "ExnerIME.exe"), "--unsetup") { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = inst });
                    u.WaitForExit(20000);
                }
                catch (Exception) { }

            // 2. 管理者として: Inno のアンインストーラーを無音で動かす（プログラム・入力方式の登録・レジストリ・スタートメニュー）
            Say("プログラムを削除しています…");
            int code;
            try
            {
                var psi = new ProcessStartInfo(uninstaller, "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /EXNERUI") { UseShellExecute = true, Verb = "runas" };
                var p = Process.Start(psi);
                p.WaitForExit();
                code = p.ExitCode;
                // unins000.exe は一時フォルダーの写しを動かすので、本体が消えるまで待つ
                for (int i = 0; i < 600 && File.Exists(uninstaller); i++) Thread.Sleep(200);
            }
            catch (Win32Exception ex)
            {
                string msg = ex.NativeErrorCode == 1223
                    ? "アンインストールには管理者の許可が必要です。もう一度「アンインストール」を押してください。"
                    : "アンインストーラーを起動できませんでした: " + ex.Message;
                Dispatcher.Invoke(new Action(delegate { busy = false; go.IsEnabled = true; close.Visibility = Visibility.Visible; Show(start); SetError(msg); }));
                return;
            }
            if (File.Exists(uninstaller))
            {
                int c = code;
                Dispatcher.Invoke(new Action(delegate { busy = false; go.IsEnabled = true; close.Visibility = Visibility.Visible; Show(start); SetError("アンインストールできませんでした（コード " + c + "）。"); }));
                return;
            }

            // 3. 本人として: モデル・設定・覚えた変換・記録を消す（選べばユーザー辞書だけ残す）
            Say("設定とデータを削除しています…");
            foreach (var p in Process.GetProcessesByName("ExnerIME"))
                try { p.Kill(); p.WaitForExit(3000); } catch (Exception) { }
            int failed = Uninstall.DeleteUserData(localDir, roamingDir, keep);
            // キーボード一覧から外したときに残る本人の TIP のキー（Enable=0）。ExnerIME.exe --unsetup でも消すが、念のため
            try { Registry.CurrentUser.DeleteSubKeyTree(@"Software\Microsoft\CTF\TIP\{E65CA52F-D7D2-40B8-ABA6-A7FE331EF14B}", false); }
            catch (Exception) { }
            Dispatcher.Invoke(new Action(delegate
            {
                busy = false;
                close.Visibility = Visibility.Visible;
                if (failed > 0 || keep) doneNote.Visibility = Visibility.Visible;
                if (failed > 0) doneNote.Text = "一部のファイルは使用中のため削除できませんでした。パソコンの再起動後に、次のフォルダーを削除してください。\n" + localDir;
                else if (keep) doneNote.Text = "ユーザー辞書は次の場所に残しました。\n" + System.IO.Path.Combine(roamingDir, Uninstall.KeepFile);
                Show(done);
            }));
        }

        // 一時フォルダーに写した自分を、終わったあとに消す
        void DeleteSelfLater()
        {
            // 以前は 2 秒待って 1 回だけ消していて、まだ終わりきっていないと残った。消えるまで消し直す
            if (fromTemp) TempFiles.DeleteLater(self, false);
        }
    }
}
