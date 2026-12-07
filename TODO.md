# Backlog

Internal working list for the 3D station calibration. This file is intentionally
kept at the repository root (and out of the packaged docs) so it is versioned
with the code without becoming part of the published documentation.

Each item maps naturally to one issue. Suggested labels: `analysis`, `geometry`,
`storage`, `ice`, `robustness`, `research`.

Status legend: `idea` / `needs decision` / `ready` / `in progress` / `done`.

## At a glance

| ID | Issue | Item | Area | Priority | Effort | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | [#1](https://gitlab.fz-juelich.de/ibg-2/phenoseeder/3d-station-calibration/-/work_items/1) | Sub-pixel fallback is invisible in the stored data | vision, storage | High | S-M | done |
| T2 | [#2](https://gitlab.fz-juelich.de/ibg-2/phenoseeder/3d-station-calibration/-/work_items/2) | Fit an ellipse instead of a circle | vision, geometry | Low-Medium | M-L | idea / research |
| T3 | [#3](https://gitlab.fz-juelich.de/ibg-2/phenoseeder/3d-station-calibration/-/work_items/3) | Estimate `cx, cy` from semi-major-axis directions | geometry | Low | M | idea / research, likely weak for current optics |
| T4 | [#4](https://gitlab.fz-juelich.de/ibg-2/phenoseeder/3d-station-calibration/-/work_items/4) | Store centre points in the Ice pipeline | ice, storage | High | M | done |
| T5 | [#5](https://gitlab.fz-juelich.de/ibg-2/phenoseeder/3d-station-calibration/-/work_items/5) | Alternative way to find the sphere | vision | Medium | M-L | idea, needs benchmark |
| T6 | [#6](https://gitlab.fz-juelich.de/ibg-2/phenoseeder/3d-station-calibration/-/work_items/6) | Support other nozzle directions | vision, robot, storage | Medium* | L | in progress: `auto` + `along_z` shipped |
| T7 | [#7](https://gitlab.fz-juelich.de/ibg-2/phenoseeder/3d-station-calibration/-/work_items/7) | First frame is only background | pipeline | Low-Medium | S | done |
| T8 | new | Deliver an optimal robot-coordinate sampling box to the client | ice, geometry | Medium | M | needs decision |

GitLab is the canonical tracker; work items `#1`-`#7` correspond to `T1`-`T7`.
T8 still has to be opened as a work item. The GitHub repository is only a
publication mirror.

\* Medium only if stations with a non-vertical nozzle approach exist; otherwise
it is a documentation and guard-rail task.

## Suggested order

1. **T1 and T4 first.** They are data-integrity and reproducibility items, and
   together they decide the point-cache schema for T6.
2. **T7**, because it is cheap and removes an ambiguous rejection reason.
3. **T5**, because sphere/nozzle separation is the main practical robustness
   gap.
4. **T2 and T3** only as a measured experiment. Do not change the default
   geometry without an A/B run.
5. **T6** after the hardware question is answered.
6. **T8** after the next release, once the first fit is stable enough to define a
   useful sampling region.

---

## T1. Sub-pixel fallback is invisible in the stored data

**Question:** if the sub-pixel path fails, the binary circle is retained; does
that influence later analysis?

**Answer: yes, in three distinct ways.**

1. **Mixed radius estimator.** The binary-mask contour sits roughly one edge
   sigma outside the true silhouette, while the 50 % crossing does not. A
   dataset where some frames use the sub-pixel radius and some silently use the
   binary radius has a bimodal radius distribution. The sphere diameter and the
   empirical `n_sigma` blur correction in `get_nozzle_end_home_position` are
   computed from `radius`, so they are fitted to a mixture. The current
   `binary_radius` reference in `get_radius_outlier_mask` deliberately hides
   this difference from the outlier filter, which is correct for detecting
   blunders but also makes the mixture invisible.
2. **Missing centre covariance disables weighting for the whole fit.** A
   sub-pixel fit returns an analytic centre covariance. The binary fallback sets
   `center_covariance = None` in `analyze_image`, and `CalibrationSession.fit`
   uses covariance weighting only when *every* fit observation has one. One
   fallback frame therefore switches the entire fit to unweighted mode, not just
   that frame.
3. **The cache cannot explain itself.** `CalibrationAllPoints.dat` stores the
   radius, sigma, and covariance, but neither the edge method nor the binary
   radius. A stored cache therefore cannot distinguish "genuine sub-pixel" from
   "binary fallback", cannot be filtered by method, and cannot reproduce the
   covariance-weighting decision.

Fallback can happen in two places:

- `find_the_sphere_on_mask`: fewer than `_MIN_SUBPIXEL_POINTS` rays, or fewer
  than `_MIN_TRIMMED_SUBPIXEL_POINTS` after the MAD trim, leaves the binary
  boundary points in place.
- `analyze_image`: a failed border-sigma fit on the sub-pixel circle replaces
  the centre, radius, and covariance with the binary values.

**Proposed work**

- Add an explicit provenance field to `SphereObservation` and
  `CalibrationObservation`, e.g. `edge_method` in
  `{"binary", "subpixel", "subpixel_sigma_fallback"}`, plus the fallback reason.
- Record `binary_radius` and `edge_method` in the point cache (new optional
  columns; keep the existing ten-column compatibility path).
- Log fallback counts per run (debug and session summary), not only the
  single sigma message.
- Decide and document a policy. Options, in order of increasing strictness:
  (a) accept mixed observations but weight within method; (b) reject fallback
  frames when `subpixel_edges = true`; (c) accept them but never let them enter
  the sphere-diameter/`n_sigma` estimate. The current behaviour is effectively
  (a) with no accounting.
- Add a regression that forces each fallback path and checks the stored
  provenance and the weighting decision.

**Acceptance criteria**

- A cache round-trip preserves `edge_method` and `binary_radius`.
- A dataset containing one fallback frame produces a documented, deterministic
  weighting policy instead of silently disabling all covariance weights.
- The run reports how many frames used each method.

**Open question:** should fallback frames be rejected in production, or only
excluded from the diameter estimate? That is a policy choice, not a code
detail.

**Decision and implementation:** fallback frames are **rejected** when
`subpixel_edges = true`. `SphereObservation`, `CalibrationObservation`, and
`ImageAnalysisResult` carry `edge_method` (`binary`, `subpixel`,
`binary_fallback`, `unknown`) and `fallback_reason`. Both fallback sites now
reject instead of accepting the binary circle, batch analysis logs the method
counts, and the point cache stores `binary_radius`, `edge_method`, and
`fallback_reason`. Centre-covariance weighting remains all-or-nothing and logs
the missing-covariance count instead of switching modes silently.

---

## T2. Fit an ellipse instead of a circle

**Current behaviour:** `find_the_sphere_on_mask` fits a circle to the left/right
mask boundary per row. `adjust_image_center_points` then corrects the fitted
centre to the projected sphere centre with the angle-bisector relation, using
the fitted radius.

**Assessment:** a sphere under perspective projects to an ellipse, not a circle.
The effect is real but small for the current optics. A quick synthetic check
with `f = 14 800 px`, sphere distance `80 mm`, and a `6 mm` sphere gives an axis
difference of about `0.5-3 px` across the image, and an ellipse-centre offset of
about `0.5-1.1 px`; a `1 mm` sphere gives about `0.1-0.5 px`. The existing
angle-bisector correction already removes the first-order centre offset, and the
fitted RMSE is `1-4 px`, so a five-parameter ellipse fit may add variance without
improving the calibration. The important detail is that the **ellipse centre is
not the projected sphere centre**; it must still be corrected.

**Proposed work**

- Implement a direct ellipse fit as an opt-in path, reusing the sub-pixel edge
  points and retaining the circle as fallback.
- Convert the ellipse centre to the projected sphere centre before feeding the
  calibration, and preserve the same radius semantics used by the diameter and
  `n_sigma` estimators.
- A/B on the existing dark-background folders: detection parity, centre delta,
  radius trend with blur, sphere-diameter repeatability, and calibration RMSE.
- Adopt only if it improves at least one primary metric without a systematic
  regression on the `1 mm` sets.

**Acceptance criteria**

- Same or better detection count as the circle path on the benchmark set.
- Documented delta in centre, radius, RMSE, and diameter for each folder.
- No change to the default until the A/B result is reviewed.

**Open question:** the practical target is the projected sphere centre, not the
ellipse centre. Should the ellipse path replace the circle path at all, or only
serve as a cross-check and as input to T3?

---

## T3. Estimate `cx, cy` from the semi-major-axis directions

**Geometry:** for a perspective projection of a sphere, the major axis of the
silhouette ellipse lies along the radial line from the principal point to the
sphere image. Under a pure pinhole model, the major-axis lines of several
spheres therefore intersect at the principal point. The ellipse centre is also
displaced radially from the sphere-centre projection, so this is related to the
correction already used by `adjust_image_center_points`.

**Assessment: geometrically valid, numerically fragile here.** The current
field of view is narrow. In the same synthetic check as T2 the ellipse is only
about `0.1-0.5 %` non-circular for a `6 mm` sphere, i.e. an axis ratio of
`0.995-0.999`. The orientation of an almost circular ellipse is ill-conditioned:
small edge noise produces a large angle error, while a principal point within
`0.05 px` needs an angle precision of the order of `0.01 deg` at a few hundred
pixels of lever arm. Lens distortion also bends the lines, and undistorting
requires the intrinsic matrix including the very `cx, cy` being estimated.
Finally, `fix_cx_cy = true` is the packaged default, so this is not on the
critical path today.

**Proposed work**

- Synthetic study first: known principal point, realistic edge noise, current
  focal length and sphere size; measure the recovered `cx, cy` uncertainty.
- Compare against the existing free-`cx/cy` calibration fit
  (`fix_cx_cy = false`) on the same real data.
- If the synthetic uncertainty is not clearly better than the free fit, record
  the negative result and close the item rather than adding production code.

**Acceptance criteria**

- A quantitative uncertainty comparison on synthetic and real data.
- A recommendation: adopt as an independent estimate, use only as a prior, or
  reject for the current optics.

**Open question:** is the goal to replace the free principal-point fit, to
initialize it, or to validate it? Those have very different acceptance bars.

---

## T4. Store centre points in the Ice pipeline

**Current behaviour:** `SessionArchive` writes TIFF frames,
`Calibration3DPositions.csv`, `calibration_result.yaml`, and `session.yaml`. It
does **not** write the point cache. The `data` folder can be re-analyzed with
`3dsc`, but the exact centres, radii, sigmas, covariances, and directions used
for the in-memory fit are not persisted. Re-analysis may also produce different
points if the configuration or the code changed.

**Assessment:** this is a reproducibility gap, not just a convenience gap.
Keeping per-observation inputs is the only way to audit a fitted result or to
refit later without touching the images. It is also the natural place to retain
the T1 provenance fields.

**Proposed work**

- Keep the per-frame `ImageAnalysisResult` available in `CalibrationService`
  (today it is consumed by `_analyze_and_add` and discarded).
- Write `CalibrationAllPoints.dat` into the session `data` folder with the same
  schema as the folder workflow, one row per received image including rejected
  rows as `NaN`.
- Apply the same radius-outlier filter as the folder workflow before writing,
  so a later `load_stored_data = true` reproduces the session fit without a
  second filter pass.
- Write atomically on `finish`, `close`, and optionally after each successful
  fit; avoid rewriting the full table for every frame.
- Persist `binary_radius` / `edge_method` from T1 in the same change.
- Consider writing the nozzle home into `calibration_result.yaml` once
  `getOptimalNozzlePosition` has been computed.

**Acceptance criteria**

- An archived Ice session can be replayed with
  `3dsc <data> --config <session-config>` and reproduces the archived
  calibration from the cache (same matrices within a stated tolerance).
- The cache has one row per CSV image and preserves rejections as `NaN`.
- The Ice adapter test checks the cache file, not only the YAML result.

**Open question:** should the cache be written even when
`archive_sessions = false`? The current archive is optional, but the cache is
useful for any served session.

**Decision and implementation:** yes. `CalibrationService` retains every frame
analysis, and the Ice adapter writes `<data>/output/CalibrationAllPoints.dat` on
`finish`, `close`, and `abort` independently of `archive_sessions`. The cache is
written atomically, contains one row per received frame (including rejections as
`NaN`), and uses the same schema and radius filter as the folder workflow.

---

## T5. Alternative way to find the sphere

**Current behaviour:** threshold, morphological opening, largest contour,
row-extent scan from the nozzle side, cut the nozzle-side cap, then circle fit.
The main weakness is that the sphere and nozzle form one connected blob; the
detector relies on row statistics and a hard nozzle-side cut.

**Candidate approaches**

- **RANSAC circle on edge points.** Robust to nozzle arcs and partial
  occlusion; naturally replaces the current MAD trim. Use gradient magnitude
  and the expected radius range.
- **Hough circles (`HOUGH_GRADIENT_ALT`).** Simple, but sensitive to radius
  range and contrast; good as a cross-check.
- **Robot-position prior / local tracking.** After a coarse fit, predict the
  sphere centre from the robot position and search locally. This is particularly
  attractive for the incremental Ice pipeline and for the first-frames problem
  (T7). It does not solve the very first frames, so a generic detector is still
  needed.
- **Distance transform / watershed** to split the sphere from the gripper before
  contour selection.
- **Radial symmetry / gradient voting** as a centre proposal, followed by the
  existing sub-pixel fit.

**Assessment:** RANSAC on edge points plus a radius prior is the most promising
combination: it targets the actual failure mode (nozzle contamination), reuses
the sub-pixel edge machinery, and can be evaluated with the existing detection
parity and RMSE metrics. Hough is cheaper to prototype but harder to tune.
Tracking is a strong second stage, not a replacement for the first detection.

**Proposed work**

- Build a benchmark harness on the existing dark-background folders with
  detection parity, rejection reasons, runtime, and the downstream RMSE/diameter.
- Prototype RANSAC with a radius range derived from the expected sphere size and
  depth, and with the nozzle-side sector excluded as today.
- Add a local-prediction stage after the first successful fit, guarded so a
  wrong prediction cannot silently accept a bad frame.
- Keep the current detector as fallback and expose the choice in settings.

**Acceptance criteria**

- Equal or better detection count on the benchmark, with fewer hard-folder
  rejections.
- No degradation of RMSE or sphere-diameter repeatability.
- Deterministic RANSAC seed and bounded runtime per frame.

---

## T6. Support other nozzle directions

**Current behaviour:** the nozzle direction is a scalar `+1` (nozzle above) or
`-1` (nozzle below). `estimate_direction` compares top and bottom band standard
deviations; the sphere search and blur estimate cut a top/bottom cap;
`get_nozzle_end_home_position` offsets the sphere home by
`[0, sign * radius, 0]` in camera coordinates and rejects mixed directions.

**Assessment:** this is more than a detection change. If the physical nozzle
approach is not vertical in the camera frame, the nozzle-home model itself is
wrong: the offset must follow the approach direction, not camera `Y`. If only
the image is rotated or mirrored (camera mounting), a four-way or angular
direction is enough; if the nozzle really enters from the side or at an angle,
the robot/camera geometry must be revisited.

**Proposed work**

- Decide first: rotated/mirrored camera only, or genuinely arbitrary physical
  approach direction.
- Represent the nozzle direction as a 2-D unit vector (or angle) in the image
  plane, with `+1/-1` kept as a backward-compatible special case.
- Generalize the background band to the half-plane opposite the approach
  direction; generalize the cap cut to a dot product against the direction.
- Generalize the home offset to the back-projected approach direction, and
  validate it against simulated geometry before real data.
- Extend the cache with direction components or an angle; keep old caches
  loadable.
- Relax the readiness consistency check from "only `±1`" to "consistent
  direction across the session".

**Acceptance criteria**

- Synthetic frames with nozzle directions at `0`, `45`, `90`, and `180 deg`
  produce the correct sphere parameters and the correct home offset.
- Old `±1` caches still load and fit.
- The home-offset convention is documented and covered by a geometry test.

**Open question:** is the nozzle always parallel to camera `Y` on the real
stations? If yes, close this item with a documented limitation.

**Resolution (2026-12-04):** the `along_z` case (2D station, nozzle pointing
away from the camera) is implemented. `get_nozzle_end_home_position` now accepts
a camera-frame unit `nozzle_direction_vector`, `CalibrationObservation`
accepts direction `0`, and the full sphere silhouette is fitted without a
nozzle-side cut. Other named presets and an image-plane angular direction remain
open.

---

## T7. What if the first frame is just a background?

**Current behaviour:** `estimate_direction` returns `0` for a flat frame, and
`analyze_image` rejects it with `direction is undefined`. The image shape is
still carried by `ImageAnalysisResult`, so `CalibrationSession.image_size_xy`
remains correct. No observation is added, the CSV row is retained, and readiness
does not count the rejection. The Ice archive records the frame before analysis,
so the archive stays aligned.

**Assessment: already safe, but diagnostically ambiguous.** A background-only
frame cannot corrupt the fit. The practical costs are (a) a wasted frame and CSV
row, (b) a rejection reason that looks like a hardware/framing failure, and
(c) if the frame is *intended* as a background reference, nothing currently uses
it: the threshold is estimated per frame from the quiet background rows, not
from a stored reference.

**Proposed work**

- If the frame is just an accidental background: detect "no foreground" and
  reject with a distinct reason such as `background frame (no foreground)` so it
  is not confused with an undefined direction.
- If the frame is meant as a reference: add an explicit background-frame mode
  (per-pixel background subtraction or a stored background mask) behind a
  setting, and document the required CSV row.
- Make sure the folder loader's image/CSV count check still includes the
  background frame.

**Acceptance criteria**

- A first background frame followed by valid frames produces the same fit as
  the valid frames alone, and reports the distinct reason.
- If reference-background mode is added, a synthetic flat-field change is
  corrected and the fit is unchanged within tolerance.

**Open question:** is the first background frame intentional? If yes, should it
be a reference for background subtraction, or simply ignored?

**Resolution (2026-12-04):** `background_mode = "first" | "median"` treats the
frame(s) as an explicit per-pixel reference. The reference frame is stored as a
rejected row with `background reference frame`, keeps its CSV row, and does not
contribute to the fit. Automatic "no foreground" detection remains optional.

**Validation (2026-12-07):** session `procedures/6/20261207_1356` with the holder
covered, 500 frames and 497 valid. With `background_mode = "median"`,
`background_frames = 15`, `background_percentile = 20.0`,
`fixed_bg_threshold = 30`, and `nozzle_direction = "along_z"`, the mask contains
only the ~78 px sphere: apparent diameter 155.39 +/- 2.33 px, every accepted
direction is `0`, and the fit RMSE is 1.59 px. The three rejected frames
(0034, 0038, 0170) are truncated TIFF transfers, not detection failures. T7 is
validated on real 2D data.

---

## T8. Deliver an optimal sampling box in robot coordinates

**Question:** the client currently chooses the robot coordinates for the next
images itself. Once a fit exists, can the server return an axis-aligned box in
robot coordinates from which the client should sample future calibration
positions at random?

**Assessment:** this is a small Ice API addition with a real payoff. After the
first fit the camera model is known, so the server can state where the sphere
must be placed to stay fully in the field of view with a usable apparent radius
and good image coverage. Random sampling inside that box replaces trial-and-error
placement and avoids wasting frames on positions that are out of frame, clipped
at the border, or so oblique that the circle fit degrades. The main open point is
whether the box is a full 3-D box or a 2-D region at the calibrated working
distance.

**Proposed work**

- Extend `ice/CalibrationPhenoseederIcing.ice` with a dedicated method, e.g.
  `void getOptimalSamplingBox(out Point minCorner, out Point maxCorner);` or a
  `SamplingBox` struct (centre plus half extents) so the semantics are explicit;
  regenerate the Python stubs and adapt the C# client.
- Derive the region from the fitted intrinsic/extrinsic and the current sphere
  working distance:
  - project the image rectangle shrunk by a configurable pixel margin and by the
    sphere radius onto the calibrated plane;
  - back-project the four corners to robot coordinates and take the
    axis-aligned bounding box;
  - intersect with the observed working volume (the robot positions used for the
    fit, expanded by the calibrated sphere radius and an optional margin);
  - clamp the apparent sphere radius to the detector range so edge points stay
    usable across the whole box.
- Keep the box conservative: a point sampled uniformly inside it must keep the
  whole sphere inside the frame with the configured margin at the calibrated
  working distance.
- Expose the margin/scale in the procedure configuration (for example
  `sampling_box_margin_px` and `sampling_box_scale`) and document the coordinate
  convention: robot frame, axis-aligned, inclusive bounds, and whether `Z` is
  fixed or sampled.
- Return a documented error (or `NotInitialized`) before a usable fit exists,
  rather than an empty or degenerate box.
- Add an Ice adapter test: the box is finite and ordered after `finish`,
  contains the observed positions and the fitted nozzle home, and sampled corner
  points project inside the image with the configured margin for both a 3D and an
  `along_z` station.

**Acceptance criteria**

- After a successful `finish`, the client can retrieve a finite, ordered,
  non-empty box.
- Every corner and a random sample inside the box projects into the image with
  the configured margin under the fitted model.
- The box is non-empty on the current 3D data and on the 2D `along_z` data.
- The result is deterministic and covered by an adapter test.

**Open question:** should the box be a full 3-D box with an explicit `Z` range,
or a 2-D region at the calibrated plane? That decides whether the client samples
`Z` as well as `X`/`Y`.
