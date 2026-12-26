// What FocusFilter remembers between starts: <user dir>\settings.json and "Start with
// Windows", which is an entry in the registry that Windows reads when somebody signs in.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using Microsoft.Win32;

static class Settings
{
    static string FileName { get { return Path.Combine(Program.User, "settings.json"); } }

    // A missing or damaged file is an empty one
    static Dictionary<string, object> Load()
    {
        try
        {
            var all = new JavaScriptSerializer().DeserializeObject(File.ReadAllText(FileName)) as Dictionary<string, object>;
            if (all != null) return all;
        }
        catch (Exception) { }
        return new Dictionary<string, object>();
    }

    public static bool Get(string name)
    {
        object v;
        return Load().TryGetValue(name, out v) && v is bool && (bool)v;
    }

    // Everything else in the file stays. Not being able to save is no reason to stop.
    public static void Set(string name, bool value)
    {
        try
        {
            Dictionary<string, object> all = Load();
            all[name] = value;
            Directory.CreateDirectory(Program.User);
            string tmp = FileName + ".tmp";
            File.WriteAllText(tmp, new JavaScriptSerializer().Serialize(all), new UTF8Encoding(false));
            if (File.Exists(FileName)) File.Delete(FileName);
            File.Move(tmp, FileName);
        }
        catch (Exception) { }
    }
}

static class Startup
{
    const string Name = "FocusFilter", Tests = @"Software\FocusFilterTest\";
    const string Real = @"Software\Microsoft\Windows\CurrentVersion\Run";
    // Task Manager's list notes here what was switched off there
    const string RealApproved = @"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run";

    // Tests use a key of their own. Without one they get none, never the real one.
    static string Key
    {
        get
        {
            string k = Program.Env("FOCUSFILTER_RUNKEY", "");
            if (k == "") return Program.Env("FOCUSFILTER_HOME", "") == "" ? Real : null;
            if (k.StartsWith(@"HKCU\", StringComparison.OrdinalIgnoreCase)) k = k.Substring(5);
            return k.StartsWith(Tests, StringComparison.OrdinalIgnoreCase) && k.Length > Tests.Length ? k : null;
        }
    }

    static string Approved { get { return Key == Real ? RealApproved : Key + @"\Approved"; } }

    // The copy that is there to stay: a downloaded FocusFilter.exe is removed after the installation
    static string Command
    {
        get
        {
            string exe = Program.Exe, installed = Path.Combine(Program.Base, @"app\FocusFilter.exe");
            if (!Program.FromSetup && File.Exists(installed)) exe = installed;
            return "\"" + exe + "\" --tray";
        }
    }

    static object Read(string key)
    {
        using (RegistryKey k = Registry.CurrentUser.OpenSubKey(key)) return k == null ? null : k.GetValue(Name);
    }

    public static bool On
    {
        get
        {
            if (Key == null) return false;
            try
            {
                if (Read(Key) == null) return false;
                var a = Read(Approved) as byte[];
                return a == null || a.Length == 0 || (a[0] & 1) == 0;   // odd: switched off
            }
            catch (Exception) { return false; }
        }
    }

    // False if Windows does not allow it
    public static bool Set(bool on)
    {
        if (Key == null) return false;
        try
        {
            if (on) using (RegistryKey k = Registry.CurrentUser.CreateSubKey(Key)) k.SetValue(Name, Command);
            else Remove(Key);
            Remove(Approved);
            return true;
        }
        catch (Exception) { return false; }
    }

    static void Remove(string key)
    {
        using (RegistryKey k = Registry.CurrentUser.OpenSubKey(key, true)) if (k != null) k.DeleteValue(Name, false);
    }

    // The entry still names an older copy that is gone, or that the setup has replaced
    public static void Repair()
    {
        if (!On) return;
        string now = Convert.ToString(Read(Key)), old = now.Split('"').Length > 1 ? now.Split('"')[1] : "";
        if (now != Command && (Program.HasEngine || !File.Exists(old))) Set(true);
    }
}
