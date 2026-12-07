"""Offline assessment of persisted thermal and fluorescence results."""
import hashlib
import json
import math
from pathlib import Path

from pcr_mhs.protocol.parsers import InstrumentFeature, parse_fluorescence


def audit_raw_fluorescence_journal(report_dir):
    """Independently decode the original l frames for the supported Gene-9660 feature profile."""
    path = Path(report_dir) / 'trial.events.jsonl'
    summary = {'raw_packet_count': 0, 'decoded_packet_count': 0, 'decoded_value_count': 0,
               'observed_cycle_indices': [], 'observed_channel_raw_values': [],
               'observed_stage_raw_values': [], 'decoded_record_fingerprints': [],
               'decode_errors': [], 'source_path': str(path)}
    if not path.is_file():
        summary['decode_errors'].append('Original native journal is missing')
        return summary
    if path.stat().st_size > 128 * 1024 * 1024:
        summary['decode_errors'].append('Original journal exceeds the 128 MiB read limit')
        return summary
    cycles, channels, stages = set(), set(), set()
    profile = InstrumentFeature(well_count=96, is_2014=True, continuous_collection=False)
    with path.open(encoding='utf-8') as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            data = event.get('data') or {}
            if event.get('event') != 'packet_received' or data.get('command') != 'l':
                continue
            summary['raw_packet_count'] += 1
            try:
                decoded = parse_fluorescence(bytes.fromhex(data['body_hex']), profile)
                summary['decoded_packet_count'] += 1
                summary['decoded_value_count'] += sum(len(values) for values in decoded['raw_readings'])
                cycles.add(decoded['cycle'])
                channels.add(decoded['channel_raw'])
                stages.add(decoded['stage_raw'])
                row = {'stage_raw': decoded['stage_raw'], 'cycle_index': decoded['cycle'],
                       'channel_raw': decoded['channel_raw'], 'raw_readings': decoded['raw_readings']}
                summary['decoded_record_fingerprints'].append(hashlib.sha256(json.dumps(row, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest())
            except (KeyError, ValueError) as error:
                if len(summary['decode_errors']) < 10:
                    summary['decode_errors'].append(type(error).__name__ + ': ' + str(error))
    summary.update({'observed_cycle_indices': sorted(cycles), 'observed_channel_raw_values': sorted(channels),
                    'observed_stage_raw_values': sorted(stages)})
    summary['decoded_record_fingerprints'].sort()
    return summary


def audit_native_values_file(path):
    summary = {'record_count': 0, 'decoded_value_count': 0, 'observed_cycle_indices': [],
               'observed_channel_raw_values': [], 'decoded_record_fingerprints': [], 'errors': []}
    cycles, channels = set(), set()
    if path.stat().st_size > 64 * 1024 * 1024:
        summary['errors'].append('Observed values file exceeds the 64 MiB read limit')
        return summary
    with path.open(encoding='utf-8') as handle:
        for line in handle:
            try:
                record = json.loads(line)
                readings = record['raw_readings']
                if len(readings) != 96 or any(len(row) != 11 or any(type(value) is not int for value in row) for row in readings):
                    raise ValueError('Expected a 96 x 11 integer ADC matrix')
                if type(record['cycle_index']) is not int or type(record['channel_raw']) is not int:
                    raise ValueError('Cycle/channel indices must be integers')
                if type(record['stage_raw']) is not int:
                    raise ValueError('Stage index must be an integer')
                summary['record_count'] += 1
                summary['decoded_value_count'] += sum(len(row) for row in readings)
                cycles.add(record['cycle_index'])
                channels.add(record['channel_raw'])
                row = {key: record[key] for key in ('stage_raw', 'cycle_index', 'channel_raw', 'raw_readings')}
                summary['decoded_record_fingerprints'].append(hashlib.sha256(json.dumps(row, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest())
            except (KeyError, TypeError, ValueError) as error:
                if len(summary['errors']) < 10:
                    summary['errors'].append(type(error).__name__ + ': ' + str(error))
    summary.update({'observed_cycle_indices': sorted(cycles), 'observed_channel_raw_values': sorted(channels)})
    summary['decoded_record_fingerprints'].sort()
    return summary


def assess_native_processed_data(program, final, report_dir):
    """Audit the original controller's model values separately from raw ADC matrices."""
    summary = final.get('native_processed_data') or {}
    evidence = {'host_summary': summary, 'output_file': None, 'output_file_sha256': None,
                'file_error': None, 'record_count': 0, 'value_count': 0,
                'observed_cycle_indices': [], 'observed_channel_indices': []}
    try:
        filename = summary.get('output_file')
        if not isinstance(filename, str) or not filename:
            raise ValueError('Native processed model snapshot is absent')
        report_dir = Path(report_dir).resolve()
        path = (report_dir / filename).resolve()
        if not path.is_relative_to(report_dir) or not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError('Native processed snapshot must remain within its run directory and 64 MiB bound')
        fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
        evidence.update({'output_file': str(path), 'output_file_sha256': fingerprint})
        if fingerprint != summary.get('output_file_sha256'):
            raise ValueError('Native processed snapshot fingerprint differs from the host record')
        document = json.loads(path.read_text(encoding='utf-8'))
        if document.get('data_source') != 'native_processed_model':
            raise ValueError('Expected native model provenance, not raw ADC readings')
        records = document.get('records')
        if not isinstance(records, list):
            raise ValueError('Native model records must be an array')
        cycles, channels = set(), set()
        for record in records:
            if record.get('stage_index') != 1 or type(record.get('cycle_index')) is not int or type(record.get('channel_index')) is not int or record.get('well_count') != 96:
                raise ValueError('Native model record has unexpected stage, cycle, channel or well count')
            for name in ('intensities', 'raw_intensities'):
                values = record.get(name)
                if not isinstance(values, list) or len(values) != 96 or any(type(value) not in (int, float) or not math.isfinite(value) for value in values):
                    raise ValueError('Native model arrays must contain 96 finite numeric values')
            evidence['record_count'] += 1
            evidence['value_count'] += len(record['intensities'])
            cycles.add(record['cycle_index'])
            channels.add(record['channel_index'])
        evidence.update({'observed_cycle_indices': sorted(cycles), 'observed_channel_indices': sorted(channels),
                         'file_run_flr_intensity_version': document.get('run_flr_intensity_version')})
        before, after = summary.get('run_flr_intensity_version_start'), summary.get('run_flr_intensity_version_end')
        expected_cycles = list(range(program['stages'][1]['repetitions']))
        verified = (summary.get('capture_succeeded') is True and summary.get('processed_data_return_verified') is True
                    and evidence['record_count'] == summary.get('record_count') == len(expected_cycles)
                    and evidence['value_count'] == summary.get('value_count') == len(expected_cycles) * 96
                    and evidence['observed_cycle_indices'] == summary.get('observed_cycle_indices') == expected_cycles
                    and evidence['observed_channel_indices'] == summary.get('observed_channel_indices') == program.get('acquisition_channels')
                    and type(before) is int and type(after) is int and after - before >= len(expected_cycles)
                    and document.get('run_flr_intensity_version') == after)
    except (KeyError, OSError, TypeError, ValueError, OverflowError) as error:
        evidence['file_error'] = str(error)
        verified = False
    return bool(verified), evidence


def assess_terminal_run(program, preparation, status):
    """Separate thermal completion, data return and full fluorescence coverage.

    An empty block can return finite zero optical values. Passing data return concerns
    the observed values and their provenance, not amplification or sample chemistry.
    """
    invocation = status.get('invocation', {})
    final = invocation.get('trial_result') or {}
    requested = any(step.get('acquire') is True for stage in program.get('stages', []) for step in stage.get('steps', []))
    acquisition = final.get('acquisition') or {}
    thermal = status.get('physical_completion_verified') is True
    released = invocation.get('device_lease_released') is True and status.get('controller_lease') is None
    fingerprint = final.get('program', {}).get('source_sha256') == preparation['program_sha256']
    evidence = {'requested': requested, 'host_summary': acquisition,
                'raw_values_file': None, 'raw_values_file_sha256': None,
                'raw_values_file_present': False, 'file_error': None, 'independent_wire_audit': None,
                'native_values_file_audit': None}
    if requested:
        raw_path = acquisition.get('raw_values_file')
        try:
            report_dir = Path(invocation['report_dir']).resolve()
            if not isinstance(raw_path, str) or not raw_path:
                raise ValueError('Native acquisition summary did not name its observed values file')
            path = (report_dir / raw_path).resolve()
            if not path.is_relative_to(report_dir) or not path.is_file() or path.stat().st_size == 0:
                raise ValueError('Observed values file must be nonempty and remain within the run report directory')
            evidence.update({'raw_values_file': str(path), 'raw_values_file_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                             'raw_values_file_present': True})
            evidence['independent_wire_audit'] = audit_raw_fluorescence_journal(report_dir)
            evidence['native_values_file_audit'] = audit_native_values_file(path)
        except (KeyError, OSError, ValueError) as error:
            evidence['file_error'] = str(error)
    expected_channels = program.get('acquisition_channels', [])
    expected_cycles = list(range(program['stages'][1]['repetitions']))
    decoded_count = acquisition.get('decoded_value_count')
    raw_count = acquisition.get('raw_packet_count')
    counts_valid = type(decoded_count) is int and decoded_count > 0 and type(raw_count) is int and raw_count > 0
    wire = evidence['independent_wire_audit'] or {}
    values_file = evidence['native_values_file_audit'] or {}
    independent_data_valid = (counts_valid and not wire.get('decode_errors', ['missing'])
                              and not values_file.get('errors', ['missing'])
                              and wire.get('raw_packet_count') == raw_count
                              and wire.get('decoded_packet_count') == raw_count
                              and wire.get('decoded_value_count') == decoded_count
                              and values_file.get('record_count') == raw_count
                              and values_file.get('decoded_value_count') == decoded_count
                              and wire.get('decoded_record_fingerprints') == values_file.get('decoded_record_fingerprints'))
    returned = (requested and acquisition.get('requested') is True and counts_valid
                and evidence['raw_values_file_present'] and independent_data_valid)
    coverage = (returned and acquisition.get('observed_cycle_indices') == expected_cycles
                and acquisition.get('wire_data_return_verified') is True
                and acquisition.get('observed_channel_indices') == expected_channels
                and wire.get('observed_cycle_indices') == expected_cycles
                and wire.get('observed_channel_raw_values') == expected_channels
                and wire.get('observed_stage_raw_values') == [1]
                and values_file.get('observed_cycle_indices') == expected_cycles
                and values_file.get('observed_channel_raw_values') == expected_channels
                and bool(expected_channels))
    native_verified, native_evidence = (assess_native_processed_data(program, final, invocation.get('report_dir', ''))
                                        if requested else (None, None))
    rows = [
        ('原厂温控运行完成并经MCP读取结果', thermal, final),
        ('终态后释放设备占用', released, {'lease_released': invocation.get('device_lease_released'), 'controller_lease': status.get('controller_lease')}),
        ('执行计划指纹与准备一致', fingerprint, {'prepared_sha256': preparation['program_sha256'], 'native_sha256': final.get('program', {}).get('source_sha256')})]
    if requested:
        rows += [('真实荧光数据返回', returned, evidence),
                 ('荧光采集覆盖全部40循环及指定通道', coverage,
                  {'expected_cycles': expected_cycles, 'expected_channels': expected_channels,
                   'observed_cycles': acquisition.get('observed_cycle_indices'),
                   'observed_channels': acquisition.get('observed_channel_indices')}),
                 ('原厂处理模型返回40循环FAM数据', native_verified, native_evidence)]
    return {'thermal_control_passed': thermal, 'acquisition_requested': requested,
            'wire_data_return_verified': bool(returned) if requested else None,
            'acquisition_data_return_verified': bool(returned) if requested else None,
            'acquisition_full_coverage_verified': bool(coverage) if requested else None,
            'native_processed_data_return_verified': native_verified,
            'native_processed_data_evidence': native_evidence,
            'acquisition_evidence': evidence, 'safe_to_restore_configuration': released,
            'overall_test_passed': thermal and released and fingerprint and (not requested or bool(coverage and native_verified)),
            'checks': [{'name': name, 'status': 'passed' if passed else 'failed', 'evidence': item}
                       for name, passed, item in rows]}
