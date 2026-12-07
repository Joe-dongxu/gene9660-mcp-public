using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;

// .NET Framework host. The default JSONL commands inspect bytes only.
// Vendor assemblies are loaded lazily after both command authorization and
// --allow-hardware. No vendor assembly is referenced by this project at build.
internal sealed class Program
{
    private readonly string vendorBin;
    private readonly bool allowHardware;
    private readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };
    private object instrument;
    private Assembly services, models, communications;
    private static readonly Dictionary<string, string> Digests = new Dictionary<string, string> {
        { "Services.dll", "f05807d03e9c1020293d0ce55932efbc7dd48df03ca4de93aca54772ace5d926" },
        { "Models.dll", "aee1f837da429a9ed28f52c7e3d7f2d4c626fdd815cbb0a8592eb9d498d003d6" },
        { "Communictaions.dll", "7ce7d5e79d53e111b9b4c94b8505def64cd95852f74f5089dd689e763fc49779" },
        { "Commons.dll", "f27fc6a080c0ceca573c40658b514a7206b76eeef3cb63d589a93fc983ffd901" }
    };

    private Program(string root, bool enabled)
    {
        string full = Path.GetFullPath(root);
        vendorBin = String.Equals(Path.GetFileName(full), "bin", StringComparison.OrdinalIgnoreCase) ? full : Path.Combine(full, "bin");
        allowHardware = enabled;
    }

    private static int Main(string[] args)
    {
        string root = null;
        bool enabled = false;
        for (int i = 0; i < args.Length; i++) {
            if (args[i] == "--vendor-root" && i + 1 < args.Length) root = args[++i];
            else if (args[i] == "--allow-hardware") enabled = true;
            else { Console.Error.WriteLine("Usage: Gene9660Bridge.exe --vendor-root PATH [--allow-hardware]"); return 2; }
        }
        if (root == null) { Console.Error.WriteLine("--vendor-root is required"); return 2; }
        Console.InputEncoding = new UTF8Encoding(false);
        Console.OutputEncoding = new UTF8Encoding(false);
        new Program(root, enabled).Serve();
        return 0;
    }

    private void Serve()
    {
        string line;
        while ((line = Console.ReadLine()) != null) {
            string id = null;
            try {
                if (line.Length > 65536) throw new ArgumentException("Request exceeds 64 KiB");
                var request = json.Deserialize<Dictionary<string, object>>(line);
                id = Text(request, "id");
                if (String.IsNullOrEmpty(id)) throw new ArgumentException("Request id is required");
                string action = Text(request, "action");
                object data = Dispatch(action, request);
                Write(new Dictionary<string, object> { { "id", id }, { "ok", true }, { "result", data } });
            }
            catch (Exception ex) {
                while (ex is TargetInvocationException && ex.InnerException != null) ex = ex.InnerException;
                Write(new Dictionary<string, object> {
                    { "id", id }, { "ok", false }, { "error", new Dictionary<string, object> {
                        { "code", ex.GetType().Name },
                        // Never serialize arbitrary vendor exceptions/configuration values.
                        { "message", ex is NotSupportedException || ex is ArgumentException || ex is UnauthorizedAccessException ? ex.Message : "Vendor operation failed; hardware state is unverified" }
                    } }, { "hardware_verified", false }, { "observed_at", DateTime.UtcNow.ToString("o") }
                });
            }
        }
        // Do not implicitly stop or kill an instrument when the MCP pipe closes.
        // No run can be launched by this host until its pre-run chain is recovered.
    }

    private void Write(object result) { Console.WriteLine(json.Serialize(result)); Console.Out.Flush(); }
    private static string Text(Dictionary<string, object> obj, string key) {
        object value; return obj.TryGetValue(key, out value) ? value as string : null;
    }
    private static bool Flag(Dictionary<string, object> obj, string key) {
        object value; return obj.TryGetValue(key, out value) && value is bool && (bool)value;
    }
    private void Authorize(Dictionary<string, object> request) {
        if (!allowHardware || !Flag(request, "explicit_authorization"))
            throw new UnauthorizedAccessException("Hardware is disabled or this command lacks explicit authorization");
    }

    private object Dispatch(string action, Dictionary<string, object> request)
    {
        if (action == "capabilities") return new Dictionary<string, object> {
            { "protocol", "gene9660-bridge-jsonl-v1" }, { "hardware_enabled", allowHardware },
            { "default_mode", "static_only" }, { "actions", new[] { "capabilities", "inspect_installation", "connect_serial", "read_status", "read_serial", "read_run_minutes", "request_stop", "disconnect" } },
            { "start_run_supported", false }, { "hardware_tested", false },
            { "start_run_blockers", new[] { "PcrRunHelper.CheckIsRunEnable and its UI-dependent checks are not reconstructed", "Calibration/configuration/algorithm initialization and post-run report dependencies are not fully recovered", "No hardware experiment lifecycle has been validated" } }
        };
        if (action == "inspect_installation") return Inspect();
        if (action == "start_run" || action == "create_controller")
            throw new NotSupportedException("CreateController/Run signatures are known, but invoking them would bypass unrecovered vendor pre-run checks and calibration initialization");
        if (action == "read_status") return Status(); // Local property observation; does not send a packet.
        if (action != "connect_serial" && action != "read_serial" && action != "read_run_minutes" && action != "request_stop" && action != "disconnect")
            throw new ArgumentException("Unknown bridge action");
        Authorize(request);
        if (action == "connect_serial") {
            if (instrument != null) throw new ArgumentException("Already created an instrument; disconnect first");
            string address = Text(request, "address");
            if (address == null || !System.Text.RegularExpressions.Regex.IsMatch(address, "^COM[1-9][0-9]{0,3}$", System.Text.RegularExpressions.RegexOptions.IgnoreCase))
                throw new ArgumentException("An explicit COM port is required; automatic scanning is not enabled");
            LoadVendor();
            Type addressType = models.GetType("Bioer.LineGene.Models.InstrumentAddress", true);
            object destination = addressType.GetMethod("CreateSerialAddress", new[] { typeof(string) }).Invoke(null, new object[] { address });
            instrument = Activator.CreateInstance(services.GetType("Bioer.LineGene.Services.Impl.GenericInstrument", true));
            bool connected = (bool)Call(instrument, "Connect", destination);
            if (!connected) { instrument = null; throw new IOException("Vendor handshake failed"); }
            return Status();
        }
        if (action == "disconnect") {
            if (instrument == null) return new Dictionary<string, object> { { "connection_closed", true }, { "instrument_stopped", null } };
            if (Equals(Get(instrument, "IsBusy"), true)) throw new ArgumentException("Vendor reports a busy context; disconnect is refused");
            Call(instrument, "Close"); instrument = null;
            return new Dictionary<string, object> { { "connection_closed", true }, { "instrument_stopped", null } };
        }
        RequireConnection();
        if (action == "read_serial") return new Dictionary<string, object> { { "serial_no", Call(instrument, "ReadSerialNo") }, { "source", "vendor_ReadSerialNo" } };
        if (action == "read_run_minutes") return new Dictionary<string, object> { { "run_minutes", Call(instrument, "ReadRunMinutes") }, { "source", "vendor_ReadRunMinutes" } };
        if (action == "request_stop") {
            string expectedSerial = Text(request, "expected_serial_no");
            if (String.IsNullOrEmpty(expectedSerial) || !String.Equals(expectedSerial, Get(instrument, "SerialNo") as string, StringComparison.Ordinal))
                throw new ArgumentException("expected_serial_no must match this connected instrument");
            // The actual vendor StopRunProtocol is used, not process termination.
            Type protocolType = communications.GetType("Bioer.LineGene.Communications.Protocols.StopRunProtocol", true);
            MethodInfo factory = instrument.GetType().GetMethods().Single(m => m.Name == "CreateProtocol" && m.IsGenericMethodDefinition && m.GetParameters().Length == 0);
            object protocol = factory.MakeGenericMethod(protocolType).Invoke(instrument, null);
            Call(protocol, "Execute");
            return new Dictionary<string, object> { { "stop_request_executed", true }, { "instrument_stopped", null },
                { "confirmation", "unverified; vendor protocol execution is not a hardware stopped-state observation" }, { "serial_no", expectedSerial }, { "observed_at", DateTime.UtcNow.ToString("o") } };
        }
        throw new ArgumentException("Unsupported action");
    }

    private object Inspect() {
        var files = new List<object>();
        foreach (var pair in Digests) {
            string path = Path.Combine(vendorBin, pair.Key);
            string digest = File.Exists(path) ? Sha256(path) : null;
            files.Add(new Dictionary<string, object> { { "name", pair.Key }, { "exists", File.Exists(path) }, { "sha256", digest }, { "report_build_match", digest == pair.Value } });
        }
        return new Dictionary<string, object> { { "vendor_bin", vendorBin }, { "files", files }, { "vendor_assemblies_loaded", services != null }, { "hardware_tested", false }, { "host_architecture", Environment.Is64BitProcess ? "x64" : "x86" } };
    }

    private void LoadVendor() {
        if (services != null) return;
        if (!Environment.Is64BitProcess) throw new NotSupportedException("The supplied vendor native dependencies require x64");
        foreach (var pair in Digests) {
            string path = Path.Combine(vendorBin, pair.Key);
            if (!File.Exists(path) || Sha256(path) != pair.Value) throw new NotSupportedException("Vendor build fingerprint differs from the recovered interfaces: " + pair.Key);
        }
        AppDomain.CurrentDomain.AssemblyResolve += delegate(object sender, ResolveEventArgs args) {
            string name = new AssemblyName(args.Name).Name + ".dll";
            if (!Digests.ContainsKey(name)) return null;
            string path = Path.Combine(vendorBin, name);
            return Sha256(path) == Digests[name] ? Assembly.LoadFrom(path) : null;
        };
        models = Assembly.LoadFrom(Path.Combine(vendorBin, "Models.dll"));
        communications = Assembly.LoadFrom(Path.Combine(vendorBin, "Communictaions.dll"));
        services = Assembly.LoadFrom(Path.Combine(vendorBin, "Services.dll"));
    }

    private object Status() {
        bool connected = instrument != null && Equals(Get(instrument, "IsConnected"), true);
        var result = new Dictionary<string, object> { { "connected", connected }, { "source", "vendor_local_properties" },
            { "observed_at", DateTime.UtcNow.ToString("o") }, { "hardware_tested", false },
            { "run_state", "unknown" }, { "instrument_stopped", null }, { "temperature_c", null } };
        if (connected) {
            result["serial_no"] = Get(instrument, "SerialNo");
            result["channel_count"] = Get(instrument, "ChannelCount");
            result["plate_type"] = Convert.ToString(Get(instrument, "PlateType"));
            result["is_busy"] = Get(instrument, "IsBusy");
            result["is_drying"] = Get(instrument, "IsDrying");
            result["cached_run_minutes"] = Get(instrument, "HasRunMinutes");
            result["guard_task_started"] = Get(instrument, "IsGuardTaskStarted");
            result["warning"] = "IsBusy only observes this host's RunContext and does not exclude an externally running experiment";
        }
        return result;
    }

    private void RequireConnection() { if (instrument == null || !Equals(Get(instrument, "IsConnected"), true)) throw new ArgumentException("No connected instrument in this bridge session"); }
    private static object Get(object target, string property) {
        PropertyInfo value = target.GetType().GetProperty(property, BindingFlags.Public | BindingFlags.Instance);
        if (value == null) throw new MissingMemberException(target.GetType().FullName, property);
        return value.GetValue(target, null);
    }
    private static object Call(object target, string method, params object[] arguments) {
        MethodInfo info = target.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance).Single(m => m.Name == method && !m.IsGenericMethod && m.GetParameters().Length == arguments.Length);
        return info.Invoke(target, arguments);
    }
    private static string Sha256(string path) { using (var stream = File.OpenRead(path)) using (var hash = SHA256.Create()) return BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant(); }
}
