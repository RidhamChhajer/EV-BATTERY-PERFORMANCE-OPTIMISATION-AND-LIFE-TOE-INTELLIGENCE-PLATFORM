# Reproducibility

```bash
bash scripts/setup_env.sh && source .venv/bin/activate
bash scripts/fetch_data.sh      # downloads about 2.6 GB, verifies byte sizes
bash scripts/extract_data.sh    # about 13 GB on disk
pytest -q                       # data tests are skipped if data is missing
```

Phase 0 numbers asserted by `tests/test_phase0_reproduction.py` (own splits, not comparable to published benchmarks):

| Check | Expected |
|---|---|
| HUST leave-one-cell-out cycle-life error, early capacity features | 12.4 to 13.0 % (reported 12.7 %) |
| Naumann 25 C / 100 % SOC retention after 885 days | 88.9 to 89.1 % |
| EVBattery vehicle-grouped capacity error, segment features | 2.1 to 2.45 % (reported 2.29 %) |

The EVBattery test reads `engine/data/processed/evb_segments.parquet`, built by `scripts/build_data.sh`. It is skipped if absent.

Dataset files are untrusted pickles: they are only read through `engine/data/safe_unpickle.py`, which blocks every class outside an exact numpy/pandas allow-list.

## The NREL reference engine
The port in `engine/reference/` is tested against stored package outputs without needing the package: `pytest tests/test_reference_blast.py tests/test_crosscheck_blast.py`. `engine/artifacts/crosscheck_blast.json` (package outputs) and `engine/artifacts/reference_port_check.json` (how closely the port matches) are committed. To regenerate the package outputs, install BLAST-Lite in a separate Python 3.9 to 3.12 environment (it is not an app dependency; Python 3.13.x is excluded by its pin), then refresh the port check:

```bash
python3.11 -m venv /tmp/blast-venv && /tmp/blast-venv/bin/pip install blast-lite
.venv/bin/python scripts/crosscheck_blast.py --blast-python /tmp/blast-venv/bin/python
.venv/bin/python scripts/check_reference_port.py
```

`EV_ENGINE=lab` runs our own laboratory-fitted model instead (history; the phase 0 reproduction numbers above belong to it).

## Phase 1 drive replay

Run from the project root with the existing environment:

```powershell
.\.venv\Scripts\python.exe -m scripts.replay_drive
.\.venv\Scripts\python.exe -m scripts.replay_drive path/to/route.csv --ambient-c 32
```

On macOS or Linux, use `.venv/bin/python`. The built-in route is synthetic and needs no download. CSV replay uses `time_s,speed_kmh,grade_pct`. Provide strictly increasing elapsed seconds, preferably sampled at 1 Hz, with no gaps over five seconds. Include stops and dwell time. Positive grade is uphill and applies from its timestamp until the next sample. Use the observed ambient temperature for a measured trip.

The replay calculates wheel work from inertia, drag, rolling resistance and grade. The demo uses assumed 12 m bus parameters, fixed efficiencies, a battery-side regeneration limit, and a simple cooling load based on ambient temperature. The engine can also use a load-dependent traction loss term and temperature-dependent heating. The command compares net battery energy with the existing fixed-kWh/km baseline over the same distance. The built-in route exercises the equations and energy accounting.

For calibration and validation, collect time-aligned speed, grade or distance and elevation, signed battery-terminal power in kW (or pack voltage and current), and ambient temperature. Include trip and vehicle identifiers, passenger load or a load estimate, and HVAC state where available. Include several complete trips across conditions so some can be held out. Trip energy totals alone can check total demand, while drivetrain and cooling calibration need time-aligned power. Keep measured traces under `data/` and record their source and units.

To score complete held-out trips, create a manifest with `trace,ambient_c,measured_kwh`. Each trace path is relative to the manifest. The measured value is net battery-terminal energy for the same start and end timestamps, with discharge positive. Use the same manifest for every model comparison, and exclude all trips used to tune parameters.

```powershell
.\.venv\Scripts\python.exe -m scripts.evaluate_drive data/held_out.csv
```

The evaluator reports each trip's observed, simulated, and fixed-baseline energy, plus mean absolute error, signed mean bias, and median absolute percentage error. Use `--vehicle path/to/vehicle.json` with parameter names from `engine/drive.py` to evaluate a documented vehicle configuration. Omitted parameters keep their illustrative defaults.

### Phase 1 measured results

```powershell
.\.venv\Scripts\python.exe -m scripts.validate_carta_drive --output engine/artifacts/drive_phase1.json
```

This command downloads and caches approximately 27 MB on first run and needs a RAR-capable `tar` or `bsdtar` for extraction. It uses the [January 2021 BYD 751 telemetry archive](https://github.com/hdemma/hdemma.github.io/blob/317442a999e9394058c9e9f36ce12a2517eec6bf/files/notebooks/Micro_Prediction_Models/Data/BYD751_2021-01-06-0000_2021-01-16-0000.rar), [Mapzen terrain tiles](https://registry.opendata.aws/terrain-tiles/), and [ERA5 air temperature via Open-Meteo](https://open-meteo.com/en/docs/historical-weather-api). Raw files are cached under the ignored `data/drive_phase1/` directory.

The HD-EMMA archive supplies 606,182 timestamped rows of logged speed, power and location from one CARTA bus. The analysis treats positive logged electrical power as discharge, consistent with acceleration and braking in the trace. The export contains no separate traction and HVAC electrical channels. Grade is estimated from the terrain model and smoothed along the travelled distance. The loader removes stationary charging-like samples, trims prolonged idle periods, resamples to one second across gaps of up to 10 seconds, and keeps contiguous operating bouts of at least five minutes and 2 km. These bouts and five-minute windows are proxies for missions and stop-to-stop segments because the export has no route or stop IDs.

The January 6–12 operating days supply 54 training bouts. January 13–15 are held out by local operating day and supply 36 test bouts covering 394 km. The base physics model fits effective drive and regeneration efficiency, a quadratic traction loss, base auxiliary power and a heating slope with robust least squares on one-minute average power. The residual benchmark fits a gradient-boosted model on those same training days. The fitted-linear baseline learns one kWh/km rate from training bouts. The 12 m mass, drag, rolling resistance and regeneration cap are assumptions. Fitted efficiencies and auxiliary power are aggregate calibration coefficients.

| Holdout metric | Fixed 1.2 kWh/km | Fitted linear | Fitted physics | Physics with boosted residual |
|---|---:|---:|---:|---:|
| Operating bout median absolute percentage error | 11.75% | 12.39% | 8.05% | 6.48% |
| Operating bout mean absolute error | 2.32 kWh | 2.24 kWh | 1.43 kWh | 1.23 kWh |
| Five-minute window median absolute percentage error | 23.19% | 20.12% | 9.86% | 9.14% |

**R1 outcome.** Both fitted variants beat half the fitted-linear median error on the 194 five-minute windows. The operating-bout threshold was 6.20%, and both variants exceeded it. Scheduled-trip and stop-to-stop validation remains unmeasured. **R2 outcome.** The experiment provides aggregate drivetrain and auxiliary fits on one winter bus. The quadratic loss fitted to effectively zero, and the regeneration coefficient was close to its upper bound. These results do not identify separate component losses or establish transfer to another bus, summer operation, or Indian service. Those limitations matter when using the model for changes to regeneration and cooling.

## Phase 2 battery and drive-cycle ageing

```powershell
.\.venv\Scripts\python.exe -m scripts.demo_drive_ageing
.\.venv\Scripts\python.exe -m scripts.demo_drive_ageing --trace path/to/route.csv --ambient-c 25 --repeats 1
```

Both commands use the committed cell calibration and need no download. The built-in case repeats the synthetic Phase 1 route 125 times (160 km) on the 350 kWh 12 m preset. To reproduce the cell fit itself, run `.\.venv\Scripts\python.exe -m scripts.validate_calce_circuit`. It downloads about 238 MB on the first run and caches the 16 source ZIPs and parsed sheets under `data/drive_phase2/`. The compact result is `engine/artifacts/drive_phase2_calce.json`.

### Cell calibration and holdout

The one-RC model uses separate low-current OCV branches for charge and discharge, a hysteresis state, resistance that depends on SOC and test temperature, and a polarization state. Electrical parameters use cell A1-007 low-current OCV and DST. US06 and FUDS remain held out for both A1-007 and A1-008. Whole-profile results include the low-SOC cutoff region. The thermal model fixes heat capacity at 75 J/K, fits a single conductance from the DST cell-temperature channels, and uses the starting cell reading as a proxy for chamber air. It models irreversible heat only. Source: [CALCE A123 data](https://calce.umd.edu/data) and [Xing et al., 2014](https://doi.org/10.1016/j.apenergy.2013.07.008).

| Nominal chamber temperature | Voltage RMSE across 4 held-out profiles | Cell temperature RMSE |
|---:|---:|---:|
| −10 °C | 41.0–100.0 mV | 0.67–0.95 °C |
| 0 °C | 51.9–89.2 mV | 0.31–0.90 °C |
| 10 °C | 26.8–61.6 mV | 0.24–0.65 °C |
| 20 °C | 35.9–41.4 mV | 0.41–0.52 °C |
| 25 °C | 36.2–50.2 mV | 0.24–0.74 °C |
| 30 °C | 22.0–44.0 mV | 0.27–0.63 °C |
| 40 °C | 36.6–47.8 mV | 0.23–0.86 °C |
| 50 °C | 28.5–99.6 mV | 0.36–0.68 °C |

These measurements address R3 at the A123 cell level. Dynamic voltage is fit separately by chamber setpoint, with coefficients interpolated within the temperature range in the drive replay and held at the nearest fit beyond it. Temperature error is conditional on the initial sensor reading and the ambient proxy. Pack construction, balancing, cooling, and bus BMS behaviour have no measurements here.

### Drive and charge schedule

The drive replay converts battery-terminal power to SOC, cell C-rate, equivalent pack current, and cell temperature. It enforces the scenario SOC reserve, a 2.0 V discharge floor, a 3.6 V charging limit, and completion of charging before departure. The 200-series equivalent pack and 3.2 V nominal cell voltage are illustrative. The overnight charge follows the scenario's DC power limit and tapers at the cell voltage or SOC cap. Grid draw divides battery-terminal charging energy by charger efficiency.

The BLAST-Lite input retains high-resolution SOC changes and equivalent-cycle throughput, with five-minute weighted means for calendar SOC and heat rise. It adds the replay's self-heating to the scenario's monthly climate, keeping the relative heat profile fixed across months. This is a repeating representative day. The two models use depth of discharge and average C-rate stress; peak pulses are reported for checking extrapolation. The legacy representative-day forecast remains on its original path.

The 95% and 85% caps give minimum SOC of 56.2% and 46.1%, respectively, in the illustrative replay. The Sony-Murata model's median crosses 80% health at about 14.8 years for the 95% cap and stays above 80% throughout the 15-year horizon for the 85% cap. The prismatic model stays above 80% in both cases. R5 therefore has no quantified life gain supported by both models at this horizon. See `engine/artifacts/drive_phase2_demo.json` for separate model bands, C-rate, and energy.

## Phase 3 depot charging optimisation

Phase 1's operating-bout accuracy result activates the depot-charging fallback. This experiment compares charging decisions for a single bus on the same drive trace and timetable. It uses the Phase 2 cell calibration and requires no new data download.

```powershell
.\.venv\Scripts\python.exe -m scripts.optimise_depot
.\.venv\Scripts\python.exe -m scripts.optimise_depot --trace path/to/route.csv --ambient-c 25 --repeats 1
```

Use `--scenario path/to/scenario.json` for a full Scenario JSON when changing the baseline charge start, departure, cap, charger power, battery price or electricity tariff. The command derives daily distance and energy per kilometre from the replay. The baseline must complete charging and satisfy the requested route reserve. The default uses the Phase 2 160 km synthetic duty, a 95% cap, 22:00 charge start, 05:00 departure, the bundled MSEDCL HT IX tariff, and an assumed battery price of ₹12,000/kWh.

The search covers hourly local starts after arrival, the first quarter-hour slot after arrival, and the baseline start. It evaluates the baseline cap and lower caps in five-percentage-point increments. Each candidate replays the charge with the Phase 2 circuit, including voltage taper, and must restore the departure SOC before the next drive. It estimates the extra route capacity remaining at the replacement threshold by scaling the simulated SOC swing for capacity fade. The default minimum is 20% of the daily route. The route reserve is a modelled estimate.

The electricity bill integrates energy delivered in each charging interval, with the time-of-day shift applied to the energy charge and wheeling billed separately. The annual bill uses the scenario's operating days and the bundled FY 2026–27 tariff assumptions. Both ageing models score each feasible schedule. The ageing guard rejects an earlier p10 or p50 replacement in either model. If both crossings are beyond the forecast horizon, the guard compares retention at the horizon.

The search minimises annual electricity plus the larger of the two annualised pack-cost estimates. Pack cost is divided by each model's median replacement age. For a median beyond the horizon, dividing by the horizon gives an upper bound used for ranking; the result keeps the actual crossing date unknown. Electricity savings are reported directly. The illustrative result does not establish a field saving or an equal-time eco-driving energy gain.

On the built-in route the search considered 204 combinations. It ruled out 108 on feasibility and 31 on ageing. The selected plan charges to 75% from 13:00 to about 14:13. It keeps an estimated 33.0% route reserve at replacement. Annual electricity falls from ₹617,469 to ₹426,965, or ₹190,504 under the bundled tariff. Grid draw rises from 157.73 to 158.04 kWh per operating day. The saving comes from shifting charging hours. The Sony-Murata model's p10 replacement moves from 12.56 to 12.99 years and its median moves from 14.79 to beyond 15 years. The prismatic model's p10 and median are beyond the horizon in both cases. The machine-readable result is `engine/artifacts/drive_phase3_depot.json`.

## Phase 4 Drive case study

Open **Drive** in the signed-in application. The page loads the checked Phase 3 schedule, compares user-entered starts and caps on the same synthetic route, and downloads a PDF for the comparison on screen. The study uses its own illustrative inputs independently of the bus selected elsewhere in the app. The raw CSV replay and broader schedule search remain available through the Phase 3 command.

```powershell
.\.venv\Scripts\python.exe -m scripts.build_drive_study
.\.venv\Scripts\python.exe -m scripts.build_drive_study --pdf depot-study.pdf
```

This command verifies the saved Phase 3 baseline and selection against fresh replays and rebuilds `engine/artifacts/drive_phase4_study.json` for the page and report. It uses the committed Phase 2 and Phase 3 results. Regenerate those first with their respective commands when changing the underlying models or main scenario.

Moving the start alone saves about ₹191,343 in annual electricity but fails the ageing guard. Lowering the cap alone costs about ₹1,217 more in electricity and passes the guard. The combination passes both guards. These are separate comparisons with the same baseline, and the two bill effects overlap.

The sensitivity runs reuse the chosen schedule and recalculate the baseline under the same changed conditions. At +10 °C the plan falls below the 20% reserve target and fails the ageing guard. With 30% more passenger load, both guards pass. Shortening the cruise between stops increases the time to cover the same 160 km from 6.77 to 8.33 hours, so the original selected charge start falls before depot arrival. These are scenario tests for Indian operating concerns using illustrative inputs rather than field validation.

## Equal-timetable eco-driving study

Open **Drive → Open eco-driving optimiser**. The default comparison covers an illustrative 160 km duty in 6.77 hours. Use **Edit route and run** to change the stop timetable, grade and load assumptions. **Save inputs** exports a complete example (including the vehicle, pack, limits and tariff). You can edit the file and import it again. Selecting **Use current Scenario pack and tariff** applies the existing Scenario settings to a new run. For a fleet what-if, load a roster and choose a priced duty class with an electricity tariff. The forecast applies the route and depot plan to that class and uses the existing financial-year replacement and spend calculation for the whole roster.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.build_eco_study --report-dir out/eco-drive
```

The command rebuilds `engine/artifacts/eco_study.json`, the paper-style PDF and two cell trace CSVs. It uses the saved CARTA benchmark and CALCE calibration. Add `--refit` to refit and benchmark the new drivetrain on the raw cached CARTA data from Phase 1. Use `--request path/to/eco-inputs.json --output path/to/custom-study.json` for a custom route. Use a separate output path to keep the bundled demonstration available.

For a demonstration, press **Play simulation** or **Present full screen** in **Live route simulation**. **Next stop** pauses both traces at their common scheduled arrival. The battery power, SOC and cumulative energy come from the same circuit replay used for the study. Then open **How the optimiser chose the plan** to inspect its speed-profile counts, checked SOC transitions, candidate constraints and cost at each stage. Playback covers the first repetition, while the study totals cover the entire duty and depot recharge.

Each leg specifies stop separation, scheduled drive and dwell seconds, grade, speed limit and optional door and passenger settings. Supply `recorded_speed_kmh` at one-second intervals, with a zero sample at each stop, for recorded-driver replay. All legs must include a recording, and each speed integral must match the leg distance within 1 m or 0.5%. The replay estimates battery demand along the measured speed trajectory. Pack voltage and current in the exported traces are model outputs. The fixed-rate benchmark preserves the scenario's kWh/km. The constant-cruise benchmark uses the fastest feasible transition to a constant speed and back to zero at the scheduled stops.

The distance-domain dynamic programme works at stop boundaries. It chooses from discretised smooth acceleration, cruise, coast and braking profiles for each stop-to-stop arc and carries SOC in 0.5%-pack bins. This gives resolution at stops, with one-second controls inside each leg. The wear proxy adds a charge-throughput and current penalty to the route energy score. The full circuit then checks the battery replay and depot schedule. The outer search varies regeneration, cabin settings, charge start and cap on a finite grid, screening charge starts by bill before full ageing. Its result is the best feasible option evaluated by these steps. The cabin model uses a lumped heat balance with a fixed HVAC coefficient of performance, a door-open heat exchange term during dwell, and passenger heat proportional to load. Plugged-in pre-cooling is billed at the meter in minute intervals and starts after pack charging.

The component model uses wheel force as a motor torque proxy and includes copper loss, speed-dependent iron loss, inverter losses, gearbox efficiency, and blended friction and regenerative braking. The component-map refit and boosted residual were evaluated on the same chronological split as Phase 1. The 36 held-out CARTA bouts gave median absolute errors of 12.394% for the fitted constant-rate baseline, 9.573% for the physical component map, and 7.528% with the boosted residual. This misses the 6.197% whole-bout target. The boosted benchmark reached 8.409% for five-minute windows versus 20.123% for the fitted rate. It predicts aggregate energy from one bus. Assumed component maps and cabin parameters drive the synthetic optimiser because the dataset has no separate component or cabin measurements.

The example yields 15.22% battery-energy savings and 15.13% grid-energy savings at equal time, with about ₹385,590 lower annual electricity cost per bus under the bundled tariff. The cost ceiling falls by about ₹357,579. The Sony-Murata median moves from 13.07 to 12.02 years. The prismatic median remains beyond 15 years. The results therefore show a simulated energy and cost trade-off, with no demonstrated pack-life gain. The +7 °C, +1,500 kg passenger load, and 25% shorter stop spacing cases use synthetic inputs and each compare the same timetable for their baseline and candidate.

Field validation needs complete, time-aligned missions from several buses and seasons, with vehicle and trip IDs, stop IDs and times, speed, grade or GPS and elevation, signed pack power or voltage and current, and ambient temperature. Component and cabin calibration also need traction and auxiliary power, cabin temperature, HVAC commands, door state and passenger load. Use held-out whole missions and keep correlated runs in the same independent deployment block.

For R4, open **Drive → Open eco-driving optimiser → Validation evidence → Validate measured field runs**. Download either template and upload your completed CSV. **Download study PDF** includes the loaded result. For larger files, use `--field-pairs path/to/matched.csv` with the study rebuild command and set a separate `--output` path. The same validator handles both entry points.

Use the following header for measured mission totals.

```csv
group_id,mission_id,baseline_kwh,selected_kwh,baseline_s,selected_s,baseline_km,selected_km
```

Use the following header for raw telemetry.

```csv
group_id,mission_id,strategy,elapsed_s,distance_km,pack_kw,stop_id
```

Each measured pair shares a globally unique `mission_id` and an independent deployment `group_id`. Use `baseline` and `selected` for the telemetry strategies. Begin both arms at zero elapsed time and distance. Use pack power in kW, positive for discharge and negative for regeneration. Supply ordered samples no more than five seconds apart. Fill `stop_id` only at departure, each intermediate stop arrival, and the final arrival. The validator integrates pack power and checks the stop sequence and arrival times. With mission totals, the operator checks intermediate stops before supplying the data.

Use one `group_id` for missions that share operating conditions or a vehicle/day block. Distances must agree within 0.5%. Stop arrivals and finish times must agree within one second for inclusion in the equal-timetable result. Off-timetable results are reported separately. R4 requires five independent groups, median savings of at least 5% and a 95% paired group-bootstrap interval above zero. The bundled study awaits measured matched runs.

For R1/R2, declare the training and holdout assignments before fitting and record complete one-second stop-to-stop samples. Use this header.

```csv
bus_id,season,group_id,mission_id,segment_id,split,time_s,speed_kmh,grade_pct,ambient_c,pack_kw
```

Use `train` or `holdout` for `split`, elapsed `time_s` from the mission departure, and repeat the shared boundary sample in adjacent segments. Include dwell as part of the chronological segments. For transfer tests, assign whole vehicles or seasons to the holdout. The validator enforces complete missions and rejects groups that cross the split. It compares the fitted component model and boosted residual against both constant-rate baselines. The JSON reports errors by mission, stop segment, vehicle and season. It measures aggregate pack energy. Separate component tests need the corresponding measured component channels.

```powershell
.\.venv\Scripts\python.exe -m scripts.validate_field_drivetrain data/field/missions.csv --output out/eco-drive/field-drivetrain.json
```
