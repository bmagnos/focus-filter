// Stands in for Updater.cs until that is there; delete it then. Finds nothing, unless a test
// sets FOCUSFILTER_STUB_UPDATE to a version (with FOCUSFILTER_STUB_FAIL the download fails).
using System;
using System.IO;
using System.Threading;

static class Updater
{
    public static string Current { get { return "0.0.0"; } }

    public static void CheckInBackground(Action<string> found)
    {
        string v = Program.Env("FOCUSFILTER_STUB_UPDATE", "");
        ThreadPool.QueueUserWorkItem(delegate { Thread.Sleep(500); if (v != "") found(v); });
    }

    public static bool DownloadAndRun(string version, Action<int> percent, out string error)
    {
        error = null;
        for (int i = 0; i <= 100; i += 10)
        {
            percent(i);
            Thread.Sleep(100);
            if (i == 50 && Program.Env("FOCUSFILTER_STUB_FAIL", "") != "") { error = "stub: no connection"; return false; }
        }
        File.WriteAllText(Path.Combine(Program.User, "stub-setup-started.txt"), version);
        return true;
    }
}
