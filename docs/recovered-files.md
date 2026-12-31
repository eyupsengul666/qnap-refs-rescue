# What was recovered

The result on the disk this tool was written for: **193 of 193 backup files, 14.18 TB
(12.90 TiB), from 14 Veeam jobs.** Windows could not mount the volume at all.

Names are replaced and times left out, because they belong to a company. Dates, types and
sizes (rounded) are real.

| job | full `.vbk` | incremental `.vib` | metadata `.vbm` | size | backups from |
|-----|-----|-----|-----|------|------|
| job-01 | 2 | 1 | 1 | 5.60 TB | 2026-11-29 to 2026-12-06 |
| job-02 | 2 | 1 | 1 | 5.60 TB | 2026-11-29 to 2026-12-06 |
| job-03 | 3 | 17 | 1 | 665.4 GB | 2026-11-07 to 2026-12-10 |
| job-04 | 8 | 48 | 4 | 595.8 GB | 2026-11-28 to 2026-12-11 |
| job-05 | 2 | 3 | 1 | 518.6 GB | 2026-03-06 to 2026-12-07 |
| job-06 | 3 | 9 | 1 | 221.4 GB | 2026-11-29 to 2026-12-10 |
| job-07 | 2 | 11 | 1 | 217.3 GB | 2026-11-29 to 2026-12-11 |
| job-08 | 2 | 12 | 1 | 197.5 GB | 2026-11-28 to 2026-12-11 |
| job-09 | 2 | 0 | 1 | 135.0 GB | 2026-11-29 to 2026-12-06 |
| job-10 | 2 | 0 | 1 | 115.2 GB | 2026-11-29 to 2026-12-06 |
| job-11 | 2 | 11 | 1 | 112.6 GB | 2026-11-29 to 2026-12-11 |
| job-12 | 1 | 1 | 1 | 72.7 GB | 2025-10-09 to 2025-12-17 |
| job-13 | 2 | 10 | 1 | 70.9 GB | 2026-11-29 to 2026-12-10 |
| job-14 | 3 | 16 | 1 | 58.2 GB | 2026-11-08 to 2026-12-10 |
| **total** | **36** | **140** | **17** | **14.18 TB** | |

## What was checked, and what was not

- **Reading:** every file was read from start to end. Every block of the `.vbk` and `.vib`
  files matched the checksum that Windows had stored. There were no read errors. The `.vbm`
  files have no checksums on the disk.
- **Copy, all files:** number, sizes and dates are the same as on the source. The first and
  the last MiB of every file and some random places were compared, 1,179 samples in total,
  without a difference.
- **Copy, complete comparison:** done for 3.54 TB, 25 percent, without a difference. It was
  stopped there because the new disk was needed. The rest was only sampled.
- **Restore:** one backup, a 54 GiB full one, was restored with Veeam from an earlier copy.
  The virtual machine started and worked. The other backups have not been restored yet.
- **Program:** this copy was made with the prototype of this tool, not with version 0.1.0.
  The maps of both were compared: all 216,421,967 clusters of the 193 files and their
  checksums are at the same place on the disk. The README says what was read with this code.
  Two bugs were fixed after that, in the handling of damaged directories and damaged file
  records. None of these files was affected. The real disk was not available any more for a
  new run.

The map lists 194 files. The one that is missing here is a 129 byte `desktop.ini` from the
Windows recycle bin.

## All files

<details>
<summary>193 files</summary>

```text
   2.76 TB  job-01/2026-11-29.vbk
   58.8 GB  job-01/2026-12-05.vib
   2.78 TB  job-01/2026-12-06.vbk
   42.7 KB  job-01/metadata.vbm
   2.76 TB  job-02/2026-11-29.vbk
   61.2 GB  job-02/2026-12-05.vib
   2.78 TB  job-02/2026-12-06.vbk
   42.7 KB  job-02/metadata.vbm
  182.2 GB  job-03/2026-11-07.vbk
    8.1 GB  job-03/2026-11-08.vib
    7.8 GB  job-03/2026-11-09.vib
   12.5 GB  job-03/2026-11-10.vib
   13.3 GB  job-03/2026-11-11.vib
   13.1 GB  job-03/2026-11-12.vib
    7.7 GB  job-03/2026-11-13.vib
  171.6 GB  job-03/2026-11-28.vbk
    8.4 GB  job-03/2026-11-29.vib
    5.5 GB  job-03/2026-11-30.vib
    5.4 GB  job-03/2026-12-01.vib
    6.3 GB  job-03/2026-12-02.vib
    5.0 GB  job-03/2026-12-03.vib
    8.2 GB  job-03/2026-12-04.vib
  175.0 GB  job-03/2026-12-05.vbk
    5.1 GB  job-03/2026-12-06.vib
    8.1 GB  job-03/2026-12-07.vib
    5.5 GB  job-03/2026-12-08.vib
   11.2 GB  job-03/2026-12-09.vib
    5.3 GB  job-03/2026-12-10.vib
  323.9 KB  job-03/metadata.vbm
   30.9 GB  job-04/vm-1/2026-11-28.vbk
    3.6 GB  job-04/vm-1/2026-11-29.vib
    2.1 GB  job-04/vm-1/2026-11-30.vib
    1.7 GB  job-04/vm-1/2026-12-01.vib
    1.8 GB  job-04/vm-1/2026-12-02.vib
    1.8 GB  job-04/vm-1/2026-12-03.vib
    1.6 GB  job-04/vm-1/2026-12-04.vib
   30.7 GB  job-04/vm-1/2026-12-05.vbk
    4.3 GB  job-04/vm-1/2026-12-06.vib
    1.4 GB  job-04/vm-1/2026-12-07.vib
    4.4 GB  job-04/vm-1/2026-12-08.vib
    6.6 GB  job-04/vm-1/2026-12-09.vib
    2.9 GB  job-04/vm-1/2026-12-10.vib
    2.4 GB  job-04/vm-1/2026-12-11.vib
   96.3 KB  job-04/vm-1/metadata.vbm
   85.6 GB  job-04/vm-2/2026-11-28.vbk
    1.7 GB  job-04/vm-2/2026-11-29.vib
    1.6 GB  job-04/vm-2/2026-11-30.vib
    1.5 GB  job-04/vm-2/2026-12-01.vib
    1.6 GB  job-04/vm-2/2026-12-02.vib
    1.7 GB  job-04/vm-2/2026-12-03.vib
    1.6 GB  job-04/vm-2/2026-12-04.vib
   85.5 GB  job-04/vm-2/2026-12-05.vbk
    1.6 GB  job-04/vm-2/2026-12-06.vib
    1.6 GB  job-04/vm-2/2026-12-07.vib
    1.7 GB  job-04/vm-2/2026-12-08.vib
    1.5 GB  job-04/vm-2/2026-12-09.vib
    1.7 GB  job-04/vm-2/2026-12-10.vib
    1.7 GB  job-04/vm-2/2026-12-11.vib
  433.4 KB  job-04/vm-2/metadata.vbm
   69.2 GB  job-04/vm-3/2026-11-28.vbk
    1.8 GB  job-04/vm-3/2026-11-29.vib
    1.7 GB  job-04/vm-3/2026-11-30.vib
    1.2 GB  job-04/vm-3/2026-12-01.vib
    1.4 GB  job-04/vm-3/2026-12-02.vib
    1.3 GB  job-04/vm-3/2026-12-03.vib
    1.2 GB  job-04/vm-3/2026-12-04.vib
   69.4 GB  job-04/vm-3/2026-12-05.vbk
    2.5 GB  job-04/vm-3/2026-12-06.vib
    1.8 GB  job-04/vm-3/2026-12-07.vib
    1.8 GB  job-04/vm-3/2026-12-08.vib
   10.6 GB  job-04/vm-3/2026-12-09.vib
    6.6 GB  job-04/vm-3/2026-12-10.vib
    3.1 GB  job-04/vm-3/2026-12-11.vib
   96.3 KB  job-04/vm-3/metadata.vbm
   46.2 GB  job-04/vm-4/2026-11-28.vbk
    3.3 GB  job-04/vm-4/2026-11-29.vib
    3.7 GB  job-04/vm-4/2026-11-30.vib
    3.5 GB  job-04/vm-4/2026-12-01.vib
    3.9 GB  job-04/vm-4/2026-12-02.vib
    3.3 GB  job-04/vm-4/2026-12-03.vib
    3.9 GB  job-04/vm-4/2026-12-04.vib
   46.3 GB  job-04/vm-4/2026-12-05.vbk
    3.3 GB  job-04/vm-4/2026-12-06.vib
    3.9 GB  job-04/vm-4/2026-12-07.vib
    3.3 GB  job-04/vm-4/2026-12-08.vib
    3.6 GB  job-04/vm-4/2026-12-09.vib
    3.9 GB  job-04/vm-4/2026-12-10.vib
    3.4 GB  job-04/vm-4/2026-12-11.vib
   96.3 KB  job-04/vm-4/metadata.vbm
  131.2 GB  job-05/2026-03-06.vbk
  395.0 MB  job-05/2026-03-06.vib
  130.3 GB  job-05/2026-11-13.vib
  142.8 GB  job-05/2026-11-22.vbk
  113.9 GB  job-05/2026-12-07.vib
   37.4 KB  job-05/metadata.vbm
   55.4 GB  job-06/2026-11-29.vbk
    3.8 GB  job-06/2026-11-30.vib
    5.5 GB  job-06/2026-12-01.vib
    6.1 GB  job-06/2026-12-02.vib
    9.3 GB  job-06/2026-12-03.vib
    5.9 GB  job-06/2026-12-04.vib
   55.2 GB  job-06/2026-12-05.vbk
   55.4 GB  job-06/2026-12-06.vbk
    2.3 GB  job-06/2026-12-07.vib
    5.2 GB  job-06/2026-12-08.vib
   12.0 GB  job-06/2026-12-09.vib
    5.2 GB  job-06/2026-12-10.vib
   82.6 KB  job-06/metadata.vbm
   87.6 GB  job-07/2026-11-29.vbk
    3.4 GB  job-07/2026-11-30.vib
    2.8 GB  job-07/2026-12-01.vib
    4.1 GB  job-07/2026-12-02.vib
    2.8 GB  job-07/2026-12-03.vib
    5.2 GB  job-07/2026-12-04.vib
    3.5 GB  job-07/2026-12-05.vib
   88.0 GB  job-07/2026-12-06.vbk
    2.5 GB  job-07/2026-12-07.vib
    2.7 GB  job-07/2026-12-08.vib
    3.4 GB  job-07/2026-12-09.vib
    5.7 GB  job-07/2026-12-10.vib
    5.7 GB  job-07/2026-12-11.vib
   91.0 KB  job-07/metadata.vbm
   98.7 GB  job-08/2026-11-28.vbk
    2.7 MB  job-08/2026-11-29.vib
    2.7 MB  job-08/2026-11-30.vib
    2.7 MB  job-08/2026-12-01.vib
    2.7 MB  job-08/2026-12-02.vib
    2.7 MB  job-08/2026-12-03.vib
    2.7 MB  job-08/2026-12-04.vib
   98.7 GB  job-08/2026-12-05.vbk
    2.7 MB  job-08/2026-12-06.vib
    2.7 MB  job-08/2026-12-07.vib
    2.7 MB  job-08/2026-12-08.vib
    2.7 MB  job-08/2026-12-09.vib
    2.7 MB  job-08/2026-12-10.vib
    2.7 MB  job-08/2026-12-11.vib
  174.8 KB  job-08/metadata.vbm
   67.4 GB  job-09/2026-11-29.vbk
   67.6 GB  job-09/2026-12-06.vbk
   20.8 KB  job-09/metadata.vbm
   57.6 GB  job-10/2026-11-29.vbk
   57.6 GB  job-10/2026-12-06.vbk
   18.1 KB  job-10/metadata.vbm
   48.7 GB  job-11/2026-11-29.vbk
  796.7 MB  job-11/2026-11-30.vib
  899.3 MB  job-11/2026-12-01.vib
    1.7 GB  job-11/2026-12-02.vib
  914.9 MB  job-11/2026-12-03.vib
  923.1 MB  job-11/2026-12-04.vib
    1.6 GB  job-11/2026-12-05.vib
   49.3 GB  job-11/2026-12-06.vbk
    1.3 GB  job-11/2026-12-07.vib
    1.2 GB  job-11/2026-12-08.vib
    2.1 GB  job-11/2026-12-09.vib
    1.4 GB  job-11/2026-12-10.vib
    1.9 GB  job-11/2026-12-11.vib
   90.0 KB  job-11/metadata.vbm
   56.7 GB  job-12/2025-10-09.vbk
   16.0 GB  job-12/2025-12-17.vib
   64.2 KB  job-12/metadata.vbm
   33.4 GB  job-13/2026-11-29.vbk
  266.9 MB  job-13/2026-11-30.vib
  200.3 MB  job-13/2026-12-01.vib
  421.5 MB  job-13/2026-12-02.vib
  244.6 MB  job-13/2026-12-03.vib
  284.0 MB  job-13/2026-12-04.vib
  302.2 MB  job-13/2026-12-05.vib
   33.7 GB  job-13/2026-12-06.vbk
  353.0 MB  job-13/2026-12-07.vib
    1.3 GB  job-13/2026-12-08.vib
  279.9 MB  job-13/2026-12-09.vib
  243.7 MB  job-13/2026-12-10.vib
   81.6 KB  job-13/metadata.vbm
   18.9 GB  job-14/2026-11-08.vbk
   34.5 MB  job-14/2026-11-09.vib
   33.4 MB  job-14/2026-11-10.vib
   35.8 MB  job-14/2026-11-11.vib
   39.5 MB  job-14/2026-11-12.vib
   43.7 MB  job-14/2026-11-13.vib
   35.2 MB  job-14/2026-11-14.vib
   19.1 GB  job-14/2026-11-29.vbk
   34.0 MB  job-14/2026-11-30.vib
   30.4 MB  job-14/2026-12-01.vib
  166.7 MB  job-14/2026-12-02.vib
   29.0 MB  job-14/2026-12-03.vib
  116.4 MB  job-14/2026-12-04.vib
   31.8 MB  job-14/2026-12-05.vib
   19.3 GB  job-14/2026-12-06.vbk
   31.1 MB  job-14/2026-12-07.vib
  164.5 MB  job-14/2026-12-08.vib
   31.7 MB  job-14/2026-12-09.vib
   37.7 MB  job-14/2026-12-10.vib
   90.4 KB  job-14/metadata.vbm
```

</details>
