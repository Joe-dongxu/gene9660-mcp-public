using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Linq.Expressions;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

// Isolated engineering trial host. Not part of the general MCP control surface.
// Build: Framework64\v4.0.30319\csc.exe /r:System.Web.Extensions.dll /r:System.Core.dll /out:FunctionalTrialHost.exe FunctionalTrialHost.cs
// Default only initializes a shadow installation and creates an in-memory program.
// --preflight-only opens the explicit COM port and performs the native preflight.
// --execute is additionally required to invoke the original controller.Run().
internal sealed class FunctionalTrialHost
{
    private static readonly Dictionary<string,string> Digests = new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase) {
        {"Services.dll","f05807d03e9c1020293d0ce55932efbc7dd48df03ca4de93aca54772ace5d926"},
        {"Models.dll","aee1f837da429a9ed28f52c7e3d7f2d4c626fdd815cbb0a8592eb9d498d003d6"},
        {"Communictaions.dll","7ce7d5e79d53e111b9b4c94b8505def64cd95852f74f5089dd689e763fc49779"},
        {"Commons.dll","f27fc6a080c0ceca573c40658b514a7206b76eeef3cb63d589a93fc983ffd901"}
    };
    private readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength=4*1024*1024 };
    private readonly object outputLock=new object();
    private string root, bin, port, expectedSerial, programPath, programSha256;
    private ProgramSpec plan;
    private bool execute, preflightOnly, runInvoked;
    private volatile bool cancelRequested, runReturned, observedEnd;
    private int watchdogSeconds=600, packetCount;
    private Assembly models, services, communications;
    private object instrument, experiment, controller;
    private Exception runException;
    private StreamWriter journal;
    private long lastRuntimeTicks;
    private string reportDir;
    private readonly object telemetryLock=new object();
    private Dictionary<string,object> wireRuntime;
    private readonly HashSet<int> expectedTargets = new HashSet<int>();
    private readonly HashSet<int> observedTargets = new HashSet<int>();
    private int expectedMaximumCycle;
    private int maximumCycle=-1;
    private long lastDataTicks;
    private int fluorescencePacketCount, fluorescenceValueCount, nativeVersionLogged=-1;
    private string fluorescenceError, rawValuesPath;
    private StreamWriter rawValues;
    private readonly HashSet<int> fluorescenceCycles=new HashSet<int>();
    private readonly HashSet<int> fluorescenceChannels=new HashSet<int>();
    private readonly HashSet<string> fluorescenceKeys=new HashSet<string>();

    private sealed class ProgramSpec {
        public string Name;
        public int[] AcquisitionChannels=new int[0];
        public readonly List<StageSpec> Stages=new List<StageSpec>();
    }
    private sealed class StageSpec {
        public int Repetitions;
        public readonly List<StepSpec> Steps=new List<StepSpec>();
    }
    private sealed class StepSpec {
        public double Temperature;
        public int HoldSeconds;
        public bool Acquire;
    }

    private static int Main(string[] args) {
        Console.OutputEncoding=new UTF8Encoding(false);
        try { return new FunctionalTrialHost().MainImpl(args); }
        catch(Exception ex) { while(ex is TargetInvocationException && ex.InnerException!=null) ex=ex.InnerException; Console.Error.WriteLine(ex.GetType().Name+": "+ex.Message); return 1; }
    }
    private int MainImpl(string[] args) {
        string journalPath=null;
        for(int i=0;i<args.Length;i++) {
            if(args[i]=="--vendor-root" && i+1<args.Length) root=Path.GetFullPath(args[++i]);
            else if(args[i]=="--port" && i+1<args.Length) port=args[++i];
            else if(args[i]=="--expected-serial" && i+1<args.Length) expectedSerial=args[++i];
            else if(args[i]=="--journal" && i+1<args.Length) journalPath=Path.GetFullPath(args[++i]);
            else if(args[i]=="--report-dir" && i+1<args.Length) reportDir=Path.GetFullPath(args[++i]);
            else if(args[i]=="--program-json" && i+1<args.Length) programPath=Path.GetFullPath(args[++i]);
            else if((args[i]=="--watchdog-seconds" || args[i]=="--max-seconds") && i+1<args.Length) watchdogSeconds=Int32.Parse(args[++i],CultureInfo.InvariantCulture);
            else if(args[i]=="--execute") execute=true;
            else if(args[i]=="--preflight-only") preflightOnly=true;
            else throw new ArgumentException("Unknown or incomplete argument: "+args[i]);
        }
        if(root==null) throw new ArgumentException("--vendor-root must name a verified shadow installation");
        DirectoryInfo shadowDirectory=new DirectoryInfo(root);
        if(shadowDirectory.Name!="vendor_shadow" || shadowDirectory.Parent==null || shadowDirectory.Parent.Parent==null || shadowDirectory.Parent.Parent.Name!="vendor_trials") throw new ArgumentException("Use the project runtime/vendor_trials deployment created by configure_device.py");
        if(watchdogSeconds<60 || watchdogSeconds>7200) throw new ArgumentException("Watchdog must be between 60 and 7200 seconds");
        if(execute || preflightOnly) {
            if(port==null || !Regex.IsMatch(port,@"\ACOM[1-9][0-9]*\z",RegexOptions.IgnoreCase)) throw new ArgumentException("An explicit --port COM number is required");
            if(expectedSerial==null || !Regex.IsMatch(expectedSerial,@"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\z")) throw new ArgumentException("--expected-serial must name the intended Gene-9660 instrument");
        }
        if(execute && preflightOnly) throw new ArgumentException("Choose either --execute or --preflight-only");
        // Parse the immutable plan before loading vendor code or opening a port.
        ReadProgram();
        if(reportDir!=null) {
            Directory.CreateDirectory(reportDir);
            if(journalPath==null)journalPath=Path.Combine(reportDir,"trial.events.jsonl");
        }
        if(journalPath!=null) journal=new StreamWriter(new FileStream(journalPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read),new UTF8Encoding(false)) { AutoFlush=true };
        Write("program_validated",new Dictionary<string,object>{{"hardware_opened",false},{"program",ProgramDescription()}});
        Console.CancelKeyPress += delegate(object sender,ConsoleCancelEventArgs e) { e.Cancel=true; cancelRequested=true; };
        CheckObserverOrdering();
        bin=Path.Combine(root,"bin");
        ValidateBinaries();
        LoadVendor();
        InitializeConfiguration();
        experiment=BuildThermalProgram();
        Write("model_prepared",new Dictionary<string,object> {
            {"hardware_opened",false},{"native_preflight_pending",true},{"program",ProgramDescription()},
            {"sample_description","Empty block/empty tubes engineering trial; logical A1 layout only; no sample result"}
        });
        if(!execute && !preflightOnly) { if(journal!=null) journal.Dispose(); return 0; }
        try {
            ConnectAndCheck();
            controller=Call(instrument,"CreateController",experiment);
            object nativeResult=CallStatic(services.GetType("Bioer.LineGene.Services.ExperimentEditHelpers.ExperimentEditor",true),"PrepareRunAndValidate",experiment,instrument);
            bool canRun=Equals(Get(nativeResult,"CanRun"),true);
            Write("native_preflight",new Dictionary<string,object> {
                {"can_run",canRun},{"messages",Get(nativeResult,"Messages")},{"program",ProgramDescription()},
                {"serial_no",Get(instrument,"SerialNo")},{"raw_data_mode",Get(experiment,"IsUseRawData")},
                {"own_calibration_directory_exists",Directory.Exists(Path.Combine(root,"config",expectedSerial))}
            });
            if(!canRun) throw new InvalidOperationException("Original PrepareRunAndValidate refused the program");
            ValidateAcquisitionConfiguration();
            if(preflightOnly) { Write("preflight_finished",new Dictionary<string,object>{{"run_invoked",false}}); return 0; }
            return RunAndMonitor();
        }
        finally {
            // A process boundary is not a physical stop. Never close while our native run thread remains active.
            if(instrument!=null && (!runInvoked || runReturned)) {
                try { Call(instrument,"Close"); Write("connection_closed",new Dictionary<string,object>{{"instrument_stopped",observedEnd?(object)true:null}}); }
                catch(Exception ex) { Write("close_error",Error(ex)); }
            }
            if(rawValues!=null) {rawValues.Dispose();rawValues=null;}
            if(journal!=null) journal.Dispose();
        }
    }
    private void ReadProgram() {
        plan=new ProgramSpec();
        if(programPath==null) {
            plan.Name="Short PCR temperature-control engineering trial";
            var holding=new StageSpec {Repetitions=1};
            holding.Steps.Add(new StepSpec {Temperature=95,HoldSeconds=60});
            var cycles=new StageSpec {Repetitions=3};
            cycles.Steps.Add(new StepSpec {Temperature=95,HoldSeconds=15});
            cycles.Steps.Add(new StepSpec {Temperature=60,HoldSeconds=60});
            plan.Stages.Add(holding);plan.Stages.Add(cycles);
        } else {
            byte[] bytes=File.ReadAllBytes(programPath);
            if(bytes.Length>65536)throw new ArgumentException("Program JSON exceeds the 64 KiB input limit");
            using(var hash=SHA256.Create())programSha256=BitConverter.ToString(hash.ComputeHash(bytes)).Replace("-","").ToLowerInvariant();
            string content=new UTF8Encoding(false,true).GetString(bytes);
            if(content.Length>0 && content[0]=='\ufeff')content=content.Substring(1);
            var data=ObjectMap(json.DeserializeObject(content),"program");
            if(data.ContainsKey("acquisition_channels")) {
                RequireKeys(data,"program","name","well_count","cover_temperature_c","tube_volume_ul","stages","acquisition_channels");
                plan.AcquisitionChannels=ObjectArray(data["acquisition_channels"],"acquisition_channels").Select(value=>ExactInt(value,"acquisition_channels[]")).ToArray();
                if(!plan.AcquisitionChannels.SequenceEqual(new[]{0}))throw new ArgumentException("Only verified FAM wire channel 0 is enabled for this acquisition trial");
            } else RequireKeys(data,"program","name","well_count","cover_temperature_c","tube_volume_ul","stages");
            plan.Name=data["name"] as string;
            if(String.IsNullOrWhiteSpace(plan.Name) || plan.Name.Length>200)throw new ArgumentException("program.name must be a nonempty string of at most 200 characters");
            if(ExactInt(data["well_count"],"well_count")!=96 || FiniteNumber(data["cover_temperature_c"],"cover_temperature_c")!=105 || FiniteNumber(data["tube_volume_ul"],"tube_volume_ul")!=20)
                throw new ArgumentException("This verified trial profile requires 96 wells, cover 105 C and tube volume 20 uL");
            var stages=ObjectArray(data["stages"],"stages");
            if(stages.Length<1 || stages.Length>64)throw new ArgumentException("Program must contain 1 to 64 stages");
            for(int i=0;i<stages.Length;i++) {
                string location="stages["+i+"]";
                var item=ObjectMap(stages[i],location);
                RequireKeys(item,location,"repetitions","steps");
                var stage=new StageSpec {Repetitions=ExactInt(item["repetitions"],location+".repetitions")};
                // CycleCount is a single byte on the recovered runtime wire layout.
                if(stage.Repetitions<1 || stage.Repetitions>255)throw new ArgumentException(location+".repetitions must be between 1 and 255");
                var steps=ObjectArray(item["steps"],location+".steps");
                if(steps.Length<1 || steps.Length>128)throw new ArgumentException(location+" must contain 1 to 128 steps");
                foreach(object raw in steps) {
                    var step=ObjectMap(raw,location+".step");
                    RequireKeys(step,location+".step","temperature_c","hold_seconds","acquire");
                    if(!(step["acquire"] is bool))throw new ArgumentException("acquire must be a JSON boolean");
                    double temperature=FiniteNumber(step["temperature_c"],location+".temperature_c");
                    // Preserve wire precision; do not silently round user temperatures.
                    double tenths=temperature*10d;
                    if(tenths<0 || tenths>9999 || Math.Abs(tenths-Math.Round(tenths))>0.000001)throw new ArgumentException("Temperature must be exactly representable in the recovered base100 tenths field; native preflight also validates supported temperature limits");
                    int hold=ExactInt(step["hold_seconds"],location+".hold_seconds");
                    if(hold<=0)throw new ArgumentException("hold_seconds must be a positive integer");
                    stage.Steps.Add(new StepSpec {Temperature=temperature,HoldSeconds=hold,Acquire=(bool)step["acquire"]});
                }
                plan.Stages.Add(stage);
            }
        }
        if(AcquisitionRequested() || plan.AcquisitionChannels.Length!=0) {
            if(!plan.AcquisitionChannels.SequenceEqual(new[]{0}) || plan.Stages.Count!=2
                || plan.Stages[0].Repetitions!=1 || plan.Stages[0].Steps.Count!=1
                || plan.Stages[0].Steps[0].Temperature!=95 || plan.Stages[0].Steps[0].HoldSeconds!=60 || plan.Stages[0].Steps[0].Acquire
                || plan.Stages[1].Repetitions!=40 || plan.Stages[1].Steps.Count!=2
                || plan.Stages[1].Steps[0].Temperature!=95 || plan.Stages[1].Steps[0].HoldSeconds!=10 || plan.Stages[1].Steps[0].Acquire
                || plan.Stages[1].Steps[1].Temperature!=55 || plan.Stages[1].Steps[1].HoldSeconds!=10 || !plan.Stages[1].Steps[1].Acquire)
                throw new ArgumentException("Acquisition is scoped to FAM raw channel 0 at the 55 C step of the exact authorized 40-cycle program");
        }
        expectedTargets.Clear();expectedMaximumCycle=0;
        foreach(var stage in plan.Stages) {
            expectedMaximumCycle=Math.Max(expectedMaximumCycle,stage.Repetitions-1);
            foreach(var step in stage.Steps)expectedTargets.Add(checked((int)Math.Round(step.Temperature*10d)));
        }
    }
    private bool AcquisitionRequested() {return plan!=null && plan.Stages.Any(stage=>stage.Steps.Any(step=>step.Acquire));}
    private static Dictionary<string,object> ObjectMap(object value,string location) {
        var result=value as Dictionary<string,object>;
        if(result==null)throw new ArgumentException(location+" must be a JSON object");
        return result;
    }
    private static object[] ObjectArray(object value,string location) {
        var result=value as object[];
        if(result==null)throw new ArgumentException(location+" must be a JSON array");
        return result;
    }
    private static void RequireKeys(Dictionary<string,object> data,string location,params string[] keys) {
        if(data.Count!=keys.Length || keys.Any(key=>!data.ContainsKey(key)))throw new ArgumentException(location+" must contain exactly: "+String.Join(", ",keys));
    }
    private static int ExactInt(object value,string location) {
        if(!(value is int) && !(value is long))throw new ArgumentException(location+" must be an integer JSON number");
        long result=Convert.ToInt64(value,CultureInfo.InvariantCulture);
        if(result<Int32.MinValue || result>Int32.MaxValue)throw new ArgumentException(location+" is out of integer range");
        return (int)result;
    }
    private static double FiniteNumber(object value,string location) {
        if(!(value is int) && !(value is long) && !(value is decimal) && !(value is double))throw new ArgumentException(location+" must be a finite JSON number");
        double result=Convert.ToDouble(value,CultureInfo.InvariantCulture);
        if(Double.IsNaN(result)||Double.IsInfinity(result))throw new ArgumentException(location+" must be a finite JSON number");
        return result;
    }
    private static string Sha(string path) { using(var input=File.OpenRead(path))using(var hash=SHA256.Create())return BitConverter.ToString(hash.ComputeHash(input)).Replace("-","").ToLowerInvariant(); }
    private void ValidateBinaries() {
        foreach(var item in Digests) {
            string path=Path.Combine(bin,item.Key);
            if(!File.Exists(path) || Sha(path)!=item.Value) throw new InvalidOperationException("Recovered vendor fingerprint mismatch: "+item.Key);
        }
        // The parent must verify every additional shadow binary/config against its source before launching this host.
        if(!File.Exists(Path.Combine(bin,"Algorithms.dll"))) throw new FileNotFoundException("Algorithms.dll is required for the native run-unit model");
    }
    private void LoadVendor() {
        AppDomain.CurrentDomain.AssemblyResolve += delegate(object sender,ResolveEventArgs args) {
            string name=new AssemblyName(args.Name).Name+".dll";
            string path=Path.Combine(bin,name);
            return File.Exists(path)?Assembly.LoadFrom(path):null;
        };
        Directory.SetCurrentDirectory(bin);
        models=Assembly.LoadFrom(Path.Combine(bin,"Models.dll"));
        communications=Assembly.LoadFrom(Path.Combine(bin,"Communictaions.dll"));
        services=Assembly.LoadFrom(Path.Combine(bin,"Services.dll"));
    }
    private void InitializeConfiguration() {
        var startup=Activator.CreateInstance(services.GetType("Bioer.LineGene.Services.AppStartupService",true));
        Set(startup,"WorkRootDir",root);
        Set(startup,"CultureName","zh-CN");
        Call(startup,"Startup","default");
        Type helper=services.GetType("Bioer.LineGene.Services.AppHelper",true);
        object config=GetStatic(helper,"Config");
        if(config==null || Get(config,"Setting")==null) throw new InvalidOperationException("Native Startup did not finish loading system settings");
        // Use the vendor-supported local serial mode already configured in this shadow.
        // This host does not edit settings or suppress authentication in online mode.
        if(!Equals(GetStatic(helper,"IsSingleMode"),true)) throw new InvalidOperationException("Shadow config must explicitly select the original local serial mode before this host is run");
        Write("configuration_initialized",new Dictionary<string,object>{{"root",root},{"is_single_mode",true},{"original_startup_called",true}});
    }
    private object BuildThermalProgram() {
        Type expType=models.GetType("Bioer.LineGene.Models.ExperimentType",true);
        Type plateType=models.GetType("Bioer.LineGene.Models.PlateType",true);
        object plate=plateType.GetField("Pt96",BindingFlags.Static|BindingFlags.Public).GetValue(null);
        object exp=Activator.CreateInstance(models.GetType("Bioer.LineGene.Models.Experiment",true),new object[]{Enum.Parse(expType,"Absolute"),(byte)6,plate});
        object properties=Get(exp,"Properties");
        Set(properties,"Name",plan.Name);
        Type purpose=models.GetType("Bioer.LineGene.Models.ExperimentPurpose",true);
        Set(properties,"Purpose",purpose.GetField("Normal",BindingFlags.Static|BindingFlags.Public).GetValue(null));
        Set(properties,"Comment",AcquisitionRequested()?"Empty block/empty tubes; FAM acquisition data-return engineering trial; no assay interpretation":"Empty block/empty tubes; supplied thermal program; no fluorescence acquisition or assay interpretation");
        Set(exp,"IsUseRawData",true);
        Type dyeHelper=models.GetType("Bioer.LineGene.Models.DyeHelper",true);
        object usedDyes=GetStatic(dyeHelper,"UsedDyes");
        var dyes=((IEnumerable)usedDyes).Cast<object>().ToList();
        object dye=dyes.FirstOrDefault(d=>String.Equals(Convert.ToString(Get(d,"Name")),"FAM",StringComparison.OrdinalIgnoreCase));
        if(dye==null) throw new InvalidOperationException("No original FAM dye definition is available for logical program layout");
        if(Convert.ToInt32(Get(dye,"Channel"),CultureInfo.InvariantCulture)!=1)throw new InvalidOperationException("Original FAM dye mapping differs from verified one-based channel 1");
        foreach(object item in dyes) Add(Get(exp,"Dyes"),item);
        var detector=Activator.CreateInstance(models.GetType("Bioer.LineGene.Models.Detector",true));
        Set(detector,"Name","Thermal driver logical detector");
        var assay=Activator.CreateInstance(models.GetType("Bioer.LineGene.Models.Assay",true));
        Set(assay,"Name",AcquisitionRequested()?"FAM data-return trial":"No acquisition"); Set(assay,"Dye",dye);
        Add(Get(detector,"Assays"),assay); Add(Get(exp,"Detectors"),detector);
        var sample=Activator.CreateInstance(models.GetType("Bioer.LineGene.Models.Sample",true),new object[]{"EMPTY_BLOCK_FUNCTIONAL_TRIAL"});
        Add(Get(exp,"Samples"),sample);
        object well=((IEnumerable)Get(Get(exp,"Plate"),"Wells")).Cast<object>().First();
        Set(well,"SampleId","EMPTY_BLOCK_FUNCTIONAL_TRIAL");
        var task=Activator.CreateInstance(models.GetType("Bioer.LineGene.Models.DetectorTask",true));
        object taskType=Enum.Parse(models.GetType("Bioer.LineGene.Models.AssayTaskType",true),"Unknown");
        Call(task,"AddAssayTask",detector,taskType,0d); Add(Get(well,"Tasks"),task);
        object program=Get(exp,"Program"), stages=Get(program,"Stages");
        if(Convert.ToDouble(Get(program,"CoverTemp"),CultureInfo.InvariantCulture)!=105d || Convert.ToDouble(Get(program,"TubeVolume"),CultureInfo.InvariantCulture)!=20d || !Equals(Get(program,"IsCoverEnabled"),true))
            throw new InvalidOperationException("Original RunProgram defaults differ from the verified cover 105 C / 20 uL profile");
        Call(stages,"Clear");
        foreach(var stage in plan.Stages)AddStage(stages,stage.Repetitions==1?"Holding":"Cycle",stage.Repetitions,stage.Steps.Select(step=>step.Temperature).ToArray(),stage.Steps.Select(step=>step.HoldSeconds).ToArray(),stage.Steps.Select(step=>step.Acquire).ToArray());
        if(!((byte[])Call(exp,"GetSamplingChannels")).SequenceEqual(new byte[]{1}))throw new InvalidOperationException("Native sampling channels differ from the verified FAM-only logical layout");
        // Keep the original RunProgram defaults: cover 105 C, tube 20 uL, standard block control.
        return exp;
    }
    private void AddStage(object stages,string kind,int cycles,double[] temperatures,int[] seconds,bool[] acquisition) {
        object type=Enum.Parse(models.GetType("Bioer.LineGene.Models.RunStageType",true),kind);
        object stage=Activator.CreateInstance(models.GetType("Bioer.LineGene.Models.RunStage",true),new[]{type});
        Set(stage,"CycleCount",cycles);
        for(int i=0;i<temperatures.Length;i++) {
            object step=Activator.CreateInstance(models.GetType("Bioer.LineGene.Models.RunStep",true),new[]{stage});
            Set(step,"TargetTemp",temperatures[i]); Set(step,"HoldingSeconds",seconds[i]);
            Set(step,"RampRate",4d); Set(step,"IsScan",acquisition[i]); Set(step,"IsDissociation",false);
            Add(Get(stage,"Steps"),step);
        }
        Add(stages,stage);
    }
    private void ValidateAcquisitionConfiguration() {
        if(!AcquisitionRequested())return;
        if(reportDir==null)throw new ArgumentException("Acquisition requires --report-dir for original value evidence");
        object feature=Get(instrument,"InstFeature");
        Type helper=models.GetType("Bioer.LineGene.Models.InstrumentFeatureHelper",true);
        bool is2014=Equals(CallStatic(helper,"Is2014MachineType",feature),true);
        bool continuous=Equals(CallStatic(helper,"IsContinueCaptureMachine",feature),true);
        if(!is2014 || continuous)throw new InvalidOperationException("Actual fluorescence layout differs from the verified version-5 96-well discrete-acquisition profile");
        if(!((byte[])Call(experiment,"GetSamplingChannels")).SequenceEqual(new byte[]{1}))throw new InvalidOperationException("Native preflight changed the FAM sampling channel");
        object scan=Get(experiment,"ScanMethod");
        if(!Equals(Get(scan,"IsScanAll"),true))throw new InvalidOperationException("This fluorescence trial requires the native configuration to select all scan rows");
        Write("fluorescence_configuration",new Dictionary<string,object> {
            {"profile",new Dictionary<string,object>{{"well_count",96},{"is_2014",is2014},{"continuous_collection",continuous}}},
            {"profile_source","Actual IInstrument.InstFeature version 5/Pt96 plus original InstrumentFeatureHelper methods"},
            {"expected_channels_raw",plan.AcquisitionChannels},{"native_sampling_channels_one_based",new[]{1}},
            {"channel_labels",new Dictionary<string,object>{{"0","FAM"}}},
            {"channel_mapping_source","Original dye.cfg FAM.Channel=1; GetSamplingChannels preserves it; native InitializeLastSamplingChannelIndex subtracts 1"},
            {"stage_index_mapping_verified",true},
            {"stage_index_mapping",new[]{new Dictionary<string,object>{{"stage_raw",0},{"program_stage_index",0},{"begin_step_index",0}},new Dictionary<string,object>{{"stage_raw",1},{"program_stage_index",1},{"begin_step_index",0}}}},
            {"stage_mapping_source","Original RunStage01.GetRunStage01s preserves ordinary Holding/Cycle stages without dissociation splitting"},
            {"scan_all",true},{"well_labels",ReadWellLabels()},
            {"samples_per_well",11},{"raw_unit","uncalibrated packet ADC integer"},
            {"native_data_unit","original processed intensity; model RawIntensities is not original wire ADC"},
            {"hardware_acquisition_verified",false}
        });
    }
    private object[] ReadWellLabels() {
        return ((IEnumerable)Get(Get(experiment,"Plate"),"Wells")).Cast<object>().Select((well,index)=> {
            var item=new Dictionary<string,object>{{"well_index_raw",index}};
            foreach(string key in new[]{"Name","Position","Row","Column","Index"}) {
                var property=well.GetType().GetProperty(key,BindingFlags.Public|BindingFlags.Instance);
                if(property!=null && property.GetIndexParameters().Length==0) {
                    object value=property.GetValue(well,null);
                    if(value==null || value is string || value.GetType().IsPrimitive)item[key]=value;
                }
            }
            return (object)item;
        }).ToArray();
    }
    private void ConnectAndCheck() {
        instrument=Activator.CreateInstance(services.GetType("Bioer.LineGene.Services.Impl.GenericInstrument",true));
        Type current=services.GetType("Bioer.LineGene.Services.PcrInstrument",true);
        SetStatic(current,"Current",instrument);
        object address=CallStatic(models.GetType("Bioer.LineGene.Models.InstrumentAddress",true),"CreateSerialAddress",port);
        if(!Equals(Call(instrument,"Connect",address),true)) throw new IOException("Original connection handshake failed");
        if(Convert.ToString(Get(instrument,"SerialNo"))!=expectedSerial) throw new InvalidOperationException("Actual serial does not match the scoped instrument");
        object actualPlate=Get(instrument,"PlateType");
        object expectedPlate=models.GetType("Bioer.LineGene.Models.PlateType",true).GetField("Pt96",BindingFlags.Static|BindingFlags.Public).GetValue(null);
        if(Convert.ToInt32(Get(instrument,"ChannelCount"))!=6 || !Equals(actualPlate,expectedPlate)) throw new InvalidOperationException("Instrument features differ from this six-channel 96-well trial");
        object feature=Get(instrument,"InstFeature");
        if(Convert.ToInt32(Get(feature,"Version"),CultureInfo.InvariantCulture)!=5)throw new InvalidOperationException("Instrument version differs from the verified version 5 trial profile");
        Call(instrument,"SetMustUpdateState");
        if(Equals(Get(instrument,"IsBusy"),true)) throw new InvalidOperationException("Original instrument context reports busy");
        if(Equals(Get(instrument,"IsDrying"),true)) throw new InvalidOperationException("Original instrument context reports drying");
        // Native IsNeedDry is a property on RunExperimentController, backed by IInstrument.IsNeedDry().
        // If the underlying method exists, preserve its refusal instead of silently launching a drying cycle.
        var needDry=instrument.GetType().GetMethod("IsNeedDry",BindingFlags.Public|BindingFlags.Instance,null,Type.EmptyTypes,null);
        if(needDry!=null && Equals(needDry.Invoke(instrument,null),true)) throw new InvalidOperationException("Native preflight requires drying; this thermal trial does not authorize a drying operation");
        RegisterPacketObserver();
        Write("connected",new Dictionary<string,object>{{"port",port},{"serial_no",Get(instrument,"SerialNo")},{"instrument_version",Get(feature,"Version")},{"channel_count",Get(instrument,"ChannelCount")},{"plate_type",Convert.ToString(Get(instrument,"PlateType"))},{"is_busy",Get(instrument,"IsBusy")}});
    }
    private void RegisterPacketObserver() {
        object handlers=Get(instrument,"PacketHandlers");
        Type delegateType=handlers.GetType().GetInterfaces().Where(t=>t.IsGenericType && t.GetGenericTypeDefinition()==typeof(ICollection<>)).Select(t=>t.GetGenericArguments()[0]).Single();
        Type contextType=delegateType.GetGenericArguments()[0];
        var parameter=Expression.Parameter(contextType,"context");
        var callback=Expression.Call(Expression.Constant(this),typeof(FunctionalTrialHost).GetMethod("ObservePacket",BindingFlags.Instance|BindingFlags.Public),Expression.Convert(parameter,typeof(object)));
        Delegate listener=Expression.Lambda(delegateType,callback,parameter).Compile();
        // Run() inserts its consuming handler at index zero. Keep this passive
        // observer before that handler without moving a live mutable list.
        Type orderedType=typeof(ObserverFirstList<>).MakeGenericType(delegateType);
        object ordered=Activator.CreateInstance(orderedType,new object[]{handlers,listener});
        Set(instrument,"PacketHandlers",ordered);
        Write("packet_observer_registered",new Dictionary<string,object>{{"order","observer_before_native_consumers"},{"modifies_handled_flag",false}});
    }
    private void CheckObserverOrdering() {
        var seen=new List<string>();
        Action<int> observer=delegate(int ignored){seen.Add("observer");};
        Action<int> existing=delegate(int ignored){seen.Add("existing");};
        Action<int> consuming=delegate(int ignored){seen.Add("controller");};
        var ordered=new ObserverFirstList<Action<int>>(new[]{existing},observer);
        ordered.Insert(0,consuming);
        foreach(var handler in ordered)handler(0);
        if(!seen.SequenceEqual(new[]{"observer","controller","existing"}))throw new InvalidOperationException("Packet observer ordering self-check failed");
        ordered.Remove(consuming);
        if(ordered.Count!=2 || ordered[0]!=observer || ordered[1]!=existing)throw new InvalidOperationException("Native handler removal self-check failed");
        Write("observer_order_selfcheck",new Dictionary<string,object>{{"passed",true},{"hardware_opened",false}});
    }
    public void ObservePacket(object context) {
        try {
            object packet=context.GetType().GetField("Packet").GetValue(context);
            char command=Convert.ToChar(packet.GetType().GetField("Command").GetValue(packet),CultureInfo.InvariantCulture);
            byte[] body=(byte[])packet.GetType().GetField("Body").GetValue(packet);
            int sequence=Interlocked.Increment(ref packetCount);
            Write("packet_received",new Dictionary<string,object>{{"command",command.ToString()},{"packet_sequence",sequence},{"body_hex",body==null?null:BitConverter.ToString(body).Replace("-","").ToLowerInvariant()}});
            if(command=='t' && body!=null && (body.Length==18 || body.Length==20 || body.Length==24)) {
                int target=body[14]*100+body[15];
                int cycle=body[10]-1;
                lock(telemetryLock) {
                    wireRuntime=new Dictionary<string,object> {
                        {"left_temperature_c",(body[0]*100+body[1])/10d},
                        {"middle_temperature_c",(body[2]*100+body[3])/10d},
                        {"right_temperature_c",(body[4]*100+body[5])/10d},
                        {"cover_temperature_c",body[6]*100+body[7]},
                        {"target_temperature_c",target/10d},{"stage_raw",body[8]},
                        {"step_raw",body[9]},{"cycle_index",cycle},{"cycle_count",body[17]},
                        {"remaining_step_seconds",body[11]*3600+body[12]*60+body[13]},
                        {"cover_state_raw",body[16]}
                    };
                    observedTargets.Add(target);
                    maximumCycle=Math.Max(maximumCycle,cycle);
                }
                Interlocked.Exchange(ref lastRuntimeTicks,DateTime.UtcNow.Ticks);
                Interlocked.Exchange(ref lastDataTicks,DateTime.UtcNow.Ticks);
            }
            if(runInvoked && command=='l' && AcquisitionRequested())RecordFluorescence(body,sequence);
            // Communictaions.dll PacketParser.ParseDryOrRunEnd 0x06000058 reads Body[1], exact length 2.
            if(runInvoked && command=='d' && body!=null && body.Length==2 && body[1]==(byte)'0') observedEnd=true;
        } catch(Exception ex) { Write("packet_observer_error",Error(ex)); }
    }
    // Pure bounded wire decoder for the feature profile confirmed before Run.
    private Dictionary<string,object> DecodeFluorescence(byte[] body) {
        if(body==null || body.Length!=2119)throw new InvalidDataException("Version-5 Pt96 discrete fluorescence body must contain 2119 bytes");
        if(body[1]<1)throw new InvalidDataException("Fluorescence cycle is not a valid one-based wire counter");
        var readings=new int[96][];int offset=5;
        for(int well=0;well<96;well++) {
            readings[well]=new int[11];
            for(int sample=0;sample<11;sample++){readings[well][sample]=ReadBase100(body,offset);offset+=2;}
        }
        double temperature=ReadBase100(body,3)/10d;
        return new Dictionary<string,object>{{"stage_raw",body[0]},{"cycle_index",body[1]-1},{"channel_raw",body[2]},
            {"temperature_c",temperature},{"channel_temperature_c",temperature},{"raw_readings",readings},
            {"well_count",96},{"samples_per_well",11},{"gain_raw",body[offset]},{"coefficient_k_raw",body[offset+1]},
            {"data_source","packet_adc_readings"},{"calibrated",false},{"units","uncalibrated packet ADC integer"}};
    }
    private static int ReadBase100(byte[] body,int offset) {
        if(body[offset]>=100 || body[offset+1]>=100)throw new InvalidDataException("Invalid base100 fluorescence sample digit");
        return body[offset]*100+body[offset+1];
    }
    private void RecordFluorescence(byte[] body,int sequence) {
        lock(telemetryLock){fluorescencePacketCount++;}
        try {
            var data=DecodeFluorescence(body);
            int stage=Convert.ToInt32(data["stage_raw"]),cycle=Convert.ToInt32(data["cycle_index"]),channel=Convert.ToInt32(data["channel_raw"]);
            if(stage!=1 || cycle<0 || cycle>=40 || !plan.AcquisitionChannels.Contains(channel))throw new InvalidDataException("Fluorescence stage, cycle or channel differs from the scoped acquisition plan");
            data["packet_sequence"]=sequence;data["observed_at"]=DateTime.UtcNow.ToString("o");
            using(var hash=SHA256.Create())data["body_sha256"]=BitConverter.ToString(hash.ComputeHash(body)).Replace("-","").ToLowerInvariant();
            lock(outputLock) {
                if(rawValues==null)throw new InvalidOperationException("Original ADC value journal is not open");
                rawValues.WriteLine(json.Serialize(data));
                rawValues.Flush();
            }
            lock(telemetryLock) {
                fluorescenceValueCount+=96*11;
                fluorescenceCycles.Add(cycle);fluorescenceChannels.Add(channel);fluorescenceKeys.Add(stage+":"+cycle+":"+channel);
            }
            Interlocked.Exchange(ref lastDataTicks,DateTime.UtcNow.Ticks);
            Write("fluorescence_data_received",new Dictionary<string,object>{{"packet_sequence",sequence},{"stage_raw",stage},{"cycle_index",cycle},{"channel_raw",channel},
                {"temperature_c",data["temperature_c"]},{"gain_raw",data["gain_raw"]},{"coefficient_k_raw",data["coefficient_k_raw"]},
                {"decoded_value_count",96*11},{"raw_values_file","fluorescence.raw.jsonl"},{"native_version_before_processing",Get(experiment,"RunFlrIntensityVersion")},
                {"source","original_l_packet"},{"native_processing_complete",false}});
        } catch(Exception ex) {
            lock(telemetryLock){fluorescenceError=ex.GetType().Name+": "+ex.Message;}
            if(ex is IOException || ex is ObjectDisposedException || ex is UnauthorizedAccessException)cancelRequested=true;
            Write("fluorescence_decode_error",Error(ex));
        }
    }
    private Dictionary<string,object> AcquisitionSnapshot() {
        lock(telemetryLock) {
            bool wireComplete=AcquisitionRequested() && fluorescenceError==null && fluorescenceValueCount>0
                && Enumerable.Range(0,40).All(cycle=>plan.AcquisitionChannels.All(channel=>fluorescenceKeys.Contains("1:"+cycle+":"+channel)));
            return new Dictionary<string,object>{{"requested",AcquisitionRequested()},{"channels",plan.AcquisitionChannels},
                {"expected_cycle_count",AcquisitionRequested()?40:0},{"raw_packet_count",fluorescencePacketCount},{"decoded_value_count",fluorescenceValueCount},
                {"observed_cycle_indices",fluorescenceCycles.OrderBy(value=>value).ToArray()},{"observed_channel_indices",fluorescenceChannels.OrderBy(value=>value).ToArray()},
                {"raw_values_file",rawValuesPath==null?null:"fluorescence.raw.jsonl"},{"wire_data_return_verified",wireComplete},
                {"acquisition_data_return_verified",false},{"error",fluorescenceError}};
        }
    }
    private Dictionary<string,object> ReadNativeProcessedData(bool final) {
        var records=new List<Dictionary<string,object>>();var cycles=new HashSet<int>();var channels=new HashSet<int>();
        string error=null;int version=0,values=0;bool captured=false;
        try {
            version=Convert.ToInt32(Get(experiment,"RunFlrIntensityVersion"));
            object collection=Get(experiment,"RawData");
            FieldInfo syncField=collection.GetType().GetField("SyncObj",BindingFlags.Public|BindingFlags.NonPublic|BindingFlags.Instance);
            if(syncField==null)throw new MissingFieldException("Original RawData.SyncObj lock is unavailable");
            object gate=syncField.GetValue(collection);
            if(gate==null)throw new InvalidOperationException("Original RawData synchronization object is null");
            lock(gate) {
                foreach(object row in (IEnumerable)collection) {
                    int stage=Convert.ToInt32(Get(row,"StageIndex")),cycle=Convert.ToInt32(Get(row,"CycleIndex"));
                    if(stage!=1 || cycle<0 || cycle>=40)continue;
                    foreach(int channel in plan.AcquisitionChannels) {
                        var intensities=(double[][])Get(row,"Intensities");var copied=(double[][])Get(row,"RawIntensities");
                        if(intensities==null || copied==null || channel>=intensities.Length || channel>=copied.Length
                            || intensities[channel]==null || copied[channel]==null || intensities[channel].Length!=96 || copied[channel].Length!=96)continue;
                        double[] intensity=intensities[channel].ToArray(),raw=copied[channel].ToArray();
                        if(intensity.Concat(raw).Any(value=>Double.IsNaN(value)||Double.IsInfinity(value)))throw new InvalidDataException("Native processed model contains non-finite values");
                        var record=new Dictionary<string,object>{{"stage_index",stage},{"cycle_index",cycle},{"channel_index",channel},{"well_count",96},{"temperature_c",Get(row,"Temp")}};
                        var temperatures=(double[])Get(row,"ChannelTemp");var calibrated=(bool[])Get(row,"IsCalibrated");
                        record["channel_temperature_c"]=temperatures!=null && channel<temperatures.Length?(object)temperatures[channel]:null;
                        record["is_calibrated"]=calibrated!=null && channel<calibrated.Length?(object)calibrated[channel]:null;
                        if(final){record["intensities"]=intensity;record["raw_intensities"]=raw;}
                        records.Add(record);cycles.Add(cycle);channels.Add(channel);values+=intensity.Length;
                    }
                }
            }
            captured=true;
        } catch(Exception ex){error=ex.GetType().Name+": "+ex.Message;}
        bool complete=captured && error==null && version>=40 && records.Count>=40
            && Enumerable.Range(0,40).All(cycle=>plan.AcquisitionChannels.All(channel=>records.Any(record=>Convert.ToInt32(record["cycle_index"])==cycle && Convert.ToInt32(record["channel_index"])==channel)));
        string file=null,sha=null;
        if(final && reportDir!=null) {
            try {
                file="fluorescence.native.json";string path=Path.Combine(reportDir,file);
                using(var output=new StreamWriter(new FileStream(path,FileMode.CreateNew,FileAccess.Write,FileShare.Read),new UTF8Encoding(false)))output.Write(json.Serialize(new Dictionary<string,object> {
                    {"format_version","1"},{"data_source","native_processed_model"},{"units","native_processed_intensity_units_unknown"},
                    {"run_flr_intensity_version",version},{"records",records.ToArray()},
                    {"raw_intensities_note","Original model RawIntensities copies vendor-processed intensity; it is not packet ADC"},{"error",error}}));
                sha=Sha(path);
            } catch(Exception ex){complete=false;captured=false;error=ex.GetType().Name+": "+ex.Message;}
        }
        return new Dictionary<string,object>{{"capture_succeeded",captured},{"processed_data_return_verified",complete},
            {"expected_cycle_count",40},{"observed_cycle_indices",cycles.OrderBy(value=>value).ToArray()},{"observed_channel_indices",channels.OrderBy(value=>value).ToArray()},
            {"record_count",records.Count},{"value_count",values},{"run_flr_intensity_version_start",0},{"run_flr_intensity_version_end",version},
            {"output_file",file},{"output_file_sha256",sha},{"error",error}};
    }
    private int RunAndMonitor() {
        observedEnd=false;
        Interlocked.Exchange(ref lastRuntimeTicks,0);
        Interlocked.Exchange(ref lastDataTicks,0);
        lock(telemetryLock){wireRuntime=null;observedTargets.Clear();maximumCycle=-1;}
        if(AcquisitionRequested()) {
            rawValuesPath=Path.Combine(reportDir,"fluorescence.raw.jsonl");
            rawValues=new StreamWriter(new FileStream(rawValuesPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read),new UTF8Encoding(false)){AutoFlush=true};
        }
        runInvoked=true;
        Write("run_invoking",new Dictionary<string,object>{{"program",ProgramDescription()},{"watchdog_seconds",watchdogSeconds}});
        var worker=new Thread(delegate() { try { Call(controller,"Run"); } catch(Exception ex) {runException=ex;} finally {runReturned=true;} });
        worker.IsBackground=false; worker.Start();
        DateTime started=DateTime.UtcNow;
        bool stopSent=false;
        DateTime? stopAt=null;
        while(!runReturned) {
            Thread.Sleep(1000);
            try {Write("runtime",RuntimeSnapshot());}
            catch(Exception ex) {Write("runtime_snapshot_error",Error(ex));cancelRequested=true;}
            bool timedOut=(DateTime.UtcNow-started).TotalSeconds>=watchdogSeconds;
            long seenTicks=Interlocked.Read(ref lastDataTicks);
            bool acquisitionPhase=false;
            lock(telemetryLock) {acquisitionPhase=AcquisitionRequested() && wireRuntime!=null && Convert.ToInt32(wireRuntime["stage_raw"])==1 && Convert.ToInt32(wireRuntime["step_raw"])==1;}
            // Keep the original 30-second no-runtime protection bounded. Only the
            // explicitly acquiring phase allows 30 seconds between valid t/l data;
            // other phases keep the previous 15-second established-data limit.
            int activityLimit=acquisitionPhase?30:15;
            bool telemetryLost=seenTicks!=0 ? (DateTime.UtcNow-new DateTime(seenTicks,DateTimeKind.Utc)).TotalSeconds>activityLimit : (DateTime.UtcNow-started).TotalSeconds>30;
            if(AcquisitionRequested()) {
                var native=ReadNativeProcessedData(false);int version=Convert.ToInt32(native["run_flr_intensity_version_end"]);
                if(version!=nativeVersionLogged){nativeVersionLogged=version;Write("fluorescence_native_progress",native);}
            }
            if(reportDir!=null && File.Exists(Path.Combine(reportDir,"stop.request")))cancelRequested=true;
            if(!stopSent && (cancelRequested || timedOut || telemetryLost)) {
                stopSent=true; stopAt=DateTime.UtcNow;
                RequestNativeStop(cancelRequested?"operator_cancel":timedOut?"watchdog":"telemetry_lost");
            }
            if(stopAt.HasValue && (DateTime.UtcNow-stopAt.Value).TotalSeconds>30 && !runReturned) {
                Write("stop_unconfirmed",new Dictionary<string,object>{{"instrument_stopped",(object)null},{"run_thread_active",true},{"requires_operator_attention",true}});
                stopAt=DateTime.UtcNow;
            }
        }
        worker.Join();
        if(rawValues!=null){lock(outputLock){rawValues.Dispose();rawValues=null;}}
        var result=RuntimeSnapshot();
        bool progressComplete=Equals(result["programmed_target_progress_observed"],true);
        bool nativeCompleted=Convert.ToString(result["stop_reason"])=="Completed" && Convert.ToInt32(result["run_state_code"])==2;
        if((!observedEnd || !progressComplete || !nativeCompleted || runException!=null) && !stopSent) {
            stopSent=true;RequestNativeStop(runException!=null?"native_run_exception":"run_returned_without_complete_progress");
        }
        result["run_returned"]=true; result["observed_end_packet"]=observedEnd;
        result["completed_functional_run"]=observedEnd && runException==null && !stopSent
            && Interlocked.Read(ref lastRuntimeTicks)!=0
            && nativeCompleted && progressComplete;
        result["assay_result"]=null;
        result["program"]=ProgramDescription();
        result["thermal_completion_verified"]=result["completed_functional_run"];
        var acquisition=AcquisitionSnapshot();
        if(AcquisitionRequested()) {
            var native=ReadNativeProcessedData(true);result["native_processed_data"]=native;
            acquisition["native_processed_data_return_verified"]=native["processed_data_return_verified"];
            acquisition["acquisition_data_return_verified"]=Equals(acquisition["wire_data_return_verified"],true) && Equals(native["processed_data_return_verified"],true);
            acquisition["raw_values_file_sha256"]=rawValuesPath!=null && File.Exists(rawValuesPath)?Sha(rawValuesPath):null;
        } else result["native_processed_data"]=null;
        result["acquisition"]=acquisition;
        if(runException!=null) result["run_error"]=Error(runException);
        Write("trial_result",result);
        if(reportDir!=null) using(var resultFile=new StreamWriter(new FileStream(Path.Combine(reportDir,"trial.result.json"),FileMode.CreateNew,FileAccess.Write,FileShare.Read),new UTF8Encoding(false)))resultFile.Write(json.Serialize(result));
        return Equals(result["completed_functional_run"],true)?0:3;
    }
    private void RequestNativeStop(string reason) {
        Write("stop_requested",new Dictionary<string,object>{{"reason",reason},{"instrument_stopped",(object)null}});
        try { var method=controller.GetType().GetMethods().Single(m=>m.Name=="Stop"&&m.GetParameters().Length==2); object nativeReason=Enum.Parse(method.GetParameters()[0].ParameterType,"UserStop"); method.Invoke(controller,new[]{nativeReason,(object)false}); }
        catch(Exception ex) {Write("controller_stop_error",Error(ex));}
        // Local native Stop sets a flag and may wait for the current acquisition boundary.
        // Send the original StopRunProtocol as well; never substitute process termination for a physical stop.
        try {
            Type type=communications.GetType("Bioer.LineGene.Communications.Protocols.StopRunProtocol",true);
            MethodInfo factory=instrument.GetType().GetMethods().Single(m=>m.Name=="CreateProtocol"&&m.IsGenericMethodDefinition&&m.GetParameters().Length==0);
            object protocol=factory.MakeGenericMethod(type).Invoke(instrument,null); Call(protocol,"Execute");
            Write("native_stop_protocol_executed",new Dictionary<string,object>{{"instrument_stopped",(object)null}});
        } catch(Exception ex) {Write("native_stop_protocol_error",Error(ex));}
    }
    private Dictionary<string,object> RuntimeSnapshot() {
        long seenTicks=Interlocked.Read(ref lastRuntimeTicks);
        var result=new Dictionary<string,object>{{"run_invoked",runInvoked},{"run_returned",runReturned},{"observed_packets",packetCount},{"last_runtime_observed_at",seenTicks!=0?(object)new DateTime(seenTicks,DateTimeKind.Utc).ToString("o"):null},{"observed_end_packet",observedEnd}};
        lock(telemetryLock) {
            result["wire_runtime"]=wireRuntime==null?null:new Dictionary<string,object>(wireRuntime);
            result["maximum_observed_cycle_index"]=maximumCycle;
            result["expected_maximum_cycle_index"]=expectedMaximumCycle;
            result["observed_target_temperatures_c"]=observedTargets.OrderBy(value=>value).Select(value=>value/10d).ToArray();
            result["programmed_target_progress_observed"]=expectedTargets.IsSubsetOf(observedTargets) && maximumCycle>=expectedMaximumCycle;
        }
        result["acquisition"]=AcquisitionSnapshot();
        long lastData=Interlocked.Read(ref lastDataTicks);
        result["last_valid_temperature_or_fluorescence_at"]=lastData==0?null:(object)new DateTime(lastData,DateTimeKind.Utc).ToString("o");
        if(experiment!=null) {
            result["run_state"]=Convert.ToString(Get(experiment,"RunState"));
            result["run_state_code"]=Convert.ToInt32(Get(experiment,"RunState"));
            object runtime=Get(experiment,"RuntimeInfo");
            foreach(string name in new[]{"RealTemp","CoverTemp","TargetTemp","RunStage","RunStep","RunCycle","RunSeconds","LeaveRunSeconds"}) {
                PropertyInfo property=runtime.GetType().GetProperty(name); if(property!=null)result[name]=seenTicks!=0?property.GetValue(runtime,null):null;
            }
        }
        if(controller!=null) {object context=Get(controller,"Context");result["stop_reason"]=Convert.ToString(Get(context,"StopReason")); result["fault"]=Convert.ToString(Get(context,"Falt"));}
        return result;
    }
    private object ProgramDescription() {
        return new Dictionary<string,object>{{"name",plan.Name},{"well_count",96},{"cover_temperature_c",105},{"tube_volume_ul",20},
            {"stages",plan.Stages.Select(stage=>new Dictionary<string,object>{{"repetitions",stage.Repetitions},{"steps",stage.Steps.Select(step=>new Dictionary<string,object>{{"temperature_c",step.Temperature},{"hold_seconds",step.HoldSeconds},{"acquire",step.Acquire}}).ToArray()}}).ToArray()},
            {"acquisition_channels",plan.AcquisitionChannels},{"source_path",programPath},{"source_sha256",programSha256},{"fluorescence_acquisition",AcquisitionRequested()},
            {"purpose",AcquisitionRequested()?"empty_block_FAM_acquisition_data_return":"functional_temperature_control_only"}};
    }
    private void Write(string kind,object data) {
        lock(outputLock) {
            try {
                string line=json.Serialize(new Dictionary<string,object>{{"event",kind},{"observed_at",DateTime.UtcNow.ToString("o")},{"data",data}});
                try {Console.WriteLine(line);Console.Out.Flush();} catch {cancelRequested=true;}
                try {if(journal!=null)journal.WriteLine(line);} catch {cancelRequested=true;}
            } catch {cancelRequested=true;}
        }
    }
    private static object Get(object target,string name) {return target.GetType().GetProperty(name,BindingFlags.Public|BindingFlags.Instance).GetValue(target,null);}
    private static object GetStatic(Type type,string name) {return type.GetProperty(name,BindingFlags.Public|BindingFlags.Static).GetValue(null,null);}
    private static void Set(object target,string name,object value) {target.GetType().GetProperty(name,BindingFlags.Public|BindingFlags.Instance).SetValue(target,value,null);}
    private static void SetStatic(Type type,string name,object value) {type.GetProperty(name,BindingFlags.Public|BindingFlags.Static).SetValue(null,value,null);}
    private static void Add(object collection,object value) {Call(collection,"Add",value);}
    private static object Call(object target,string name,params object[] args) {return Select(target.GetType(),name,BindingFlags.Public|BindingFlags.Instance,args).Invoke(target,args);}
    private static object CallStatic(Type type,string name,params object[] args) {return Select(type,name,BindingFlags.Public|BindingFlags.Static,args).Invoke(null,args);}
    private static MethodInfo Select(Type type,string name,BindingFlags flags,object[] args) {return type.GetMethods(flags).Single(m=>m.Name==name&&!m.IsGenericMethodDefinition&&m.GetParameters().Length==args.Length&&m.GetParameters().Select((p,i)=>args[i]==null?!p.ParameterType.IsValueType:p.ParameterType.IsInstanceOfType(args[i])).All(x=>x));}
    private static Dictionary<string,object> Error(Exception ex) {while(ex is TargetInvocationException&&ex.InnerException!=null)ex=ex.InnerException;return new Dictionary<string,object>{{"type",ex.GetType().Name},{"message",ex.Message}};}
}

// Preserve native handler order while reserving the first slot for a passive
// observer. Snapshot enumeration avoids modification during native callbacks.
internal sealed class ObserverFirstList<T> : IList<T>
{
    private readonly T observer;
    private readonly List<T> tail;
    private readonly object gate=new object();
    public ObserverFirstList(IEnumerable<T> initial,T first) {
        observer=first;
        tail=initial.Where(item=>!EqualityComparer<T>.Default.Equals(item,first)).ToList();
    }
    public T this[int index] {
        get {lock(gate){return index==0?observer:tail[index-1];}}
        set {lock(gate){if(index==0)throw new InvalidOperationException("Passive observer slot is reserved");tail[index-1]=value;}}
    }
    public int Count {get {lock(gate){return tail.Count+1;}}}
    public bool IsReadOnly {get{return false;}}
    public void Add(T item) {lock(gate){tail.Add(item);}}
    public void Insert(int index,T item) {lock(gate){if(index<0 || index>tail.Count+1)throw new ArgumentOutOfRangeException("index");tail.Insert(Math.Max(0,index-1),item);}}
    public bool Remove(T item) {lock(gate){return !EqualityComparer<T>.Default.Equals(item,observer)&&tail.Remove(item);}}
    public void RemoveAt(int index) {lock(gate){if(index==0)throw new InvalidOperationException("Passive observer slot is reserved");tail.RemoveAt(index-1);}}
    public void Clear() {lock(gate){tail.Clear();}}
    public bool Contains(T item) {return IndexOf(item)>=0;}
    public int IndexOf(T item) {lock(gate){if(EqualityComparer<T>.Default.Equals(item,observer))return 0;int index=tail.IndexOf(item);return index<0?-1:index+1;}}
    public void CopyTo(T[] array,int arrayIndex) {lock(gate){new[]{observer}.Concat(tail).ToArray().CopyTo(array,arrayIndex);}}
    public IEnumerator<T> GetEnumerator() {lock(gate){return ((IEnumerable<T>)new[]{observer}.Concat(tail).ToArray()).GetEnumerator();}}
    IEnumerator IEnumerable.GetEnumerator() {return GetEnumerator();}
}
