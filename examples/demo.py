"""Read the classroom fixture and exercise the server's batch decoder offline."""
import base64
import csv
from pathlib import Path

from protocol_excerpt import RECORD, core_hash, decode


def check(condition, description):
    if not condition:
        raise ValueError(description)


def make_batch(records):
    first, last = records[0], records[-1]
    wire = b''.join(RECORD.pack(int(row['seq']), int(row['temp100']),
                               int(row['status_hex'], 16), 255) for row in records)
    return dict(schema=1, hub_id='CLASSROOM', node_id=1,
                batch_id=f"classroom-1-{first['seq']}", invoice_no=None,
                seq_from=int(first['seq']), seq_to=int(last['seq']),
                fields=['seq','temp100','flags','batt'],
                time_synced=True, t0_epoch=int(first['epoch']), interval_s=600,
                records_b64=base64.b64encode(wire).decode('ascii'))


def main():
    fixture = Path(__file__).with_name('expected_records.csv')
    with fixture.open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    check(len(rows) == 150, 'Fixture length mismatch')
    batches = [make_batch(rows[start:start + 73]) for start in range(0,len(rows),73)]
    expected = {int(row['seq']):row for row in rows}
    seen_batches, sequences = {}, []
    for repeat in (False,True):
        for msg in batches:
            batch_key = (msg['hub_id'], msg['batch_id'])
            digest = core_hash(msg)
            records = decode(msg)
            for seq, temp100, flags, batt in records:
                row = expected[seq]
                epoch = msg['t0_epoch'] + (seq - msg['seq_from']) * msg['interval_s']
                check((temp100,flags,batt,epoch) ==
                      (int(row['temp100']),int(row['status_hex'],16),255,int(row['epoch'])),
                      f'Record mismatch at {seq}')
            if repeat:
                check(seen_batches.get(batch_key)==digest,'Repeated batch changed')
            else:
                seen_batches[batch_key] = digest
                sequences.extend(record[0] for record in records)
    check(sequences == list(range(1,151)), 'Sequence gap or duplicate')
    unsynced = dict(batches[0], time_synced=False, t0_epoch=None, interval_s=None)
    check(len(decode(unsynced))==73,'Unsynced batch mismatch')
    broken = dict(batches[0],seq_to=batches[0]['seq_to']+1)
    try:
        decode(broken)
    except ValueError:
        pass
    else:
        raise ValueError('Inconsistent range was accepted')
    print('PASS | batches 73 + 73 + 4 | 150 records match')
    print('PASS | repeated batch hashes match | unsynced accepted | bad range rejected')


if __name__=='__main__':
    main()
