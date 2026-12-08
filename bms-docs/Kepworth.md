# Kepworth RS485 (B5 5B) protocol

Reverse-engineered from the vendor `bmsTools` Windows application and RS485 captures.
This driver is read-only.

## Physical transport and framing

- 9600 baud, 8N1, half-duplex RS485; unique address per pack.
- The PC/driver is address `00`; example slave addresses are `02`, `03`, `04`.
- Frame: `B5 5B SRC DST LEN_LO LEN_HI CMD DATA... CRC_LO CRC_HI C5 5C`.
- `LEN` is a little-endian unsigned 16-bit count of command + data bytes.
- CRC-16/CCITT: polynomial `0x1021`, init `0x0000`, no reflection or final
  XOR, over bytes from `B5` through the final data byte. CRC stored low-first.
- Total frame length = `LEN + 10` bytes.
- Example read request to address 02 for realtime data:
  `B5 5B 00 02 01 00 30 EE D4 C5 5C`.
- The battery responds `SRC=02`, `DST=00`, same command, followed by payload.

## Commands

| Command | Data | Driver behavior |
| --- | --- | --- |
| `20` | Same realtime layout as `30`, used by a battery master | Not polled |
| `30` | Live pack data, cell voltages, temperatures and status | Poll continuously |
| `33` | Configured protection thresholds | Read once at startup |
| `36` | Design, remaining and full capacity | Read once at startup |
| `38` | Pack serial number | Optional startup read |
| `3A` | Hardware, boot, app versions | Required startup detection |
| `3C` | BMS serial number | Optional startup read |
| `3F` | Charge/discharge limits (vendor parser supports it) | Not used |
| `40` | Historical timestamp plus 12 opaque bytes | Not implemented |

Other vendor commands include `32` (clock), `35` (start current), `37`
(heater configuration), and `39` (extended identity). These are not used for battery monitoring.

## Realtime response (command 30, data offsets relative to byte after CMD)

| Data offset | Type | Value | Scale |
| --- | --- | --- | --- |
| 0 | U16 LE | System status | Bitfield |
| 2 | U16 LE | Warning status | Bitfield |
| 4 | U16 LE | Protection status 1 | Bitfield |
| 6 | U16 LE | Protection status 2 | Bitfield |
| 8 | U16 LE | Protection status 3 | Bitfield |
| 10 | U16 LE | Fault status | Bitfield |
| 12 | U8 | Switch status | Bitfield |
| 13 | U16 LE | Pack voltage | 0.01 V |
| 15 | I16 LE | Pack current | 0.01 A |
| 17 | U8 | SOC | % |
| 18 | I8 | SOH | % |
| 19 | U32 LE | Remaining capacity | mAh |
| 23 | U32 LE | Full capacity | mAh |
| 27 | U16 LE | Charge cycles | cycles |
| 29 | I8 | Temperature count N | count |
| 30 | N x I8 | Temperature values | degrees C |
| 30+N | I8 | Cell count M | count |
| 31+N | M x U16 LE | Cell voltages | mV |

Temperature order: MOS1, environment, MOS2, cell1, cell2, cell3, MOS3,
MOS4, MOS5, MOS6. Values below -100 mean sensor absent. For a
16-cell response N=6, M=16, and `LEN=0x46` (no optional tail).

An optional extension may follow the cell values: `K` (U8 count) followed by
K signed I16 LE currents scaled by 0.01 A. The first three are named by the
vendor UI `battery_out_ampere_1`, `battery_out_ampere_2`, and
`battery_charge_ampere`. The optional current channels are retained as separate values.

## System status

- `0001` charge MOS enabled; `0002` discharge MOS enabled.
- `0080` balancing enabled (not a per-cell bitmap).
- `0300` battery state: 0 normal, 1 full, 2 empty.
- `0020` heater-related bit: polarity unknown; kept as raw diagnostic.

## Warning bits (AlarmStatus)

| Bit | Condition |
| --- | --- |
| 0001 / 0002 | Cell OV / pack OV |
| 0004 / 0008 | Cell UV / pack UV |
| 0010 | Cell voltage imbalance |
| 0020 / 0040 | Charge / discharge overcurrent |
| 0080 | MOS overtemperature |
| 0100 / 0200 | Environment overtemperature / undertemperature |
| 0400 / 0800 | Charge overtemperature / undertemperature |
| 1000 / 2000 | Discharge overtemperature / undertemperature |
| 4000 / 8000 | Battery low / 15 minutes remaining |

Warnings map to severity 1 in SerialBattery.

## Protection bits

- Protect1: `0001` cell OV, `0002` pack OV, `0004` charge OC,
  `0010` charge undertemperature.
- Protect2: `0001` cell UV, `0002` pack UV, `0004` discharge OC,
  `0008` discharge short circuit, `0020` discharge undertemperature,
  `0040` OUT1 OC, `0100` OUT2 branch OC.
- Protect3: `0001` MOS OT, `0002` environment OT, `0004` environment UT,
  `0008` cell imbalance, `0010` Output2 (meaning unknown), `0020` shutdown.
- Fault: `0001` AFE communication failure, bits 1-9 Afuse1..9.

Mapped protections and faults become severity 2. Generic Output2 is retained
as raw status only.

## Protection parameters (command 33)

The long captured response has `LEN=0x57`; a shorter variant uses `LEN=0x4C`
and omits two leading project/customer index bytes. The following are
**absolute frame offsets in the long variant** (U16 LE):

| Offset | Parameter | Scale |
| --- | --- | --- |
| 09 / 0B | Cell OV warning / trip | 0.001 V |
| 11 / 13 | Charge OC warning / trip | A |
| 17 / 19 / 1D | Discharge OC warning / trip 1 / trip 2 | A |
| 23 / 25 | Pack OV warning / trip | 0.01 V |
| 39 / 3B | Cell UV warning / trip | 0.001 V |
| 4C / 4E | Pack UV warning / trip | 0.01 V |

Example protection thresholds: charge OC 107/110 A, discharge OC 107/110/150 A,
cell OV 3.550/3.650 V, cell UV 2.900/2.500 V, pack OV 56.00/57.60 V,
pack UV 47.20/40.80 V. The driver caps its configured maximum charge and
discharge current at the corresponding warning threshold; these are static
ceilings, **not** dynamic inverter-facing BMS limits.

## Other payloads

- `36`: three U32 LE values at data offsets 0, 4, 8: design, remaining,
  full capacity in mAh.
- `3A`: three 20-byte strings at data offsets 0, 20, 40: hardware, boot,
  application versions. Response length field `0x3D`.
- `38` / `3C`: padded serial-number strings (20 or 30 data bytes).
- `40` history (not implemented): each 16-byte record starts with a U32 LE
  Unix timestamp, followed by 12 opaque bytes.

## Unresolved

`3F` on this firmware, `40` history decoding, Output2 semantics, heater
polarity, per-cell balancing, and the physical meaning of the optional three
current channels.

## Device identity and duplicated serial numbers

Battery address should start from 0x02, 0x01 is master but does not aggregate 
information.

Some Kepworth batteries report the same factory serial number from `0x3C`
(and potentially `0x38`). The reported serial is kept as metadata, but **must
not** be used alone as the SerialBattery unique identifier. Instead the driver
uses `Kepworth_XX`, where `XX` is the configured two-digit hexadecimal RS485
slave address. Each battery on the bus must have a distinct address.

This keeps individual D-Bus settings, names, and device instances distinct
when several packs share a factory serial number. If a battery's address is
changed, its settings identity will also change. If multiple Kepworth stacks are connected to the same Venus OS system,
**addresses must also be unique across those separate stacks**, even when
they use different USB-RS485 adapters. For example, stack A can use 0x02-0x03
and stack B can use 0x04-0x05. Reusing address 0x02 on two stacks would
produce the same `Kepworth_02` settings identity.
