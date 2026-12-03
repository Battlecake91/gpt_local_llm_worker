# Avatar viewer review and migration proposal

Status: technical findings and proposed design, not an accepted implementation contract.
Review date: 2026-12-03.

Source: supplied `avatar-viewer.zip` (`ossm-vrm-viewer` v0.1.0, SHA-256 `65d1017cebdc8b185fd0cfab8bcd3626dac06dc9f7f95e230cc185413ea234c8`). The archive contains source and lockfile, not a Git history, models, room assets, animation assets or a license file. The review is static; no build, rendering, headset or performance tests were run. Confirm code and asset reuse rights before importing. The worker's existing [architecture](../architecture.md), [protocol](../protocol.md) and [security contract](../security.md) remain authoritative for SSH.

## Summary

Reuse the viewer as the starting point for the world client, not as the world simulation or authorization authority. The existing VRM, Unity animation, speech and room code addresses much of the model-dependent work. Its single active speaker, fixed avatar slots, global settings and broadcast network protocol need adaptation for a multi-NPC world. Keep the existing UI as a developer/calibration mode. Do not copy the whole repository unchanged.

The source comprises 7,879 lines across src, server, scripts and tools (including CSS), with 2,010 lines in avatar.ts and 3,440 in main.ts. Dependencies pinned in package.json include Three.js 0.184.0, @pixiv/three-vrm 3.5.3, Express 5.1.0, TypeScript 6.0.3 and Vite 8.0.16. Check dependency compatibility and lockfile before import; @types/three is 0.180.0, not the same version as Three.js.

## Source inventory and migration map

| Source | Existing responsibility | Proposed disposition |
|---|---|---|
| src/avatar.ts | VRM loading, expressions, look-at, normalized skeleton, poses, morphs, mesh visibility, animation mixer, procedural motion, grounding and arm-contact IK | Retain; separate model, expression, animation, placement, outfit, look-at and IK concerns gradually |
| src/unityAnim.ts | Unity .anim humanoid muscle and blendshape curves, sampled pose support | Retain and test with representative assets |
| tools/UnitySampledHumanoidPoseExporter.cs | Export one sampled humanoid pose from a Unity AnimationClip | Retain; extend separately for full sequences if needed |
| scripts/build-muscle-mapping.mjs | Generate calibrated muscle mapping | Retain with model-specific calibration fixtures |
| src/audioLipSync.ts | Audio-based lip sync | Retain; per-NPC playback lifecycle |
| src/lipSyncAlignment.ts, src/lipSyncText.ts | Alignment and text-driven visemes | Retain; explicit timing preferred where available |
| src/browserTts.ts | Browser TTS | Development/fallback path; browser speech concurrency is limited |
| src/avatarState.ts | Avatar state and emotion | Instantiate independently per NPC |
| src/environment.ts | GLTF/GLB scene loading, ground raycasts and movement collision rays | Retain initially; add collision proxies and semantic objects |
| src/protocol.ts | ViewerEvent union and client-side shape validation | Adapt behind a versioned transport adapter; not an authorization schema |
| src/main.ts | Rendering, camera, fixed slots, audio, event dispatch, presets, movement, UI | Extract runtime and UI responsibilities; remove active-slot dependency for remote actions |
| server/index.ts | Express, WebSocket broadcast, asset lists, viewer settings | Keep only for isolated development until replaced or adapted to authenticated world API |
| index.html, src/style.css | Configuration and debugging controls | Preserve developer mode |

### Verified limitations and risks

- `src/main.ts:694-703`: two slots, activeSlotIndex, one avatar state machine, AudioLipSync and BrowserTts. Both avatars update each frame but incoming actions largely address the selected slot. Concurrent speech, asynchronous loading and interrupted actions need independent ownership and cancellation.
- `src/protocol.ts`: events include set_speaker, set_state, set_expression, play_audio, speak_text, stop_audio, viseme, play_animation, set_environment, set_avatar_transform, set_outfit, set_morph_preset, load_model, set_camera and set_view_mode. No general entity-addressed action/result lifecycle.
- `server/index.ts:16-48`: incoming WebSocket JSON is broadcast; HTTP /api/event checks for a string type and returns the number of recipients, not execution success. Loopback binding exists, but no visible authentication or origin gate. Never expose this interface to untrusted clients.
- `server/index.ts:288-293`: settings use a temporary file and rename; review concurrent writes and lost updates. Separate preferences, scene presets and authoritative runtime state.
- `src/avatar.ts:855-900`: previous animation action is stopped; no general crossfade/transition graph. The sampled-pose path applies one exported pose and must not be mistaken for a full motion sequence.
- `src/environment.ts`: ground selection and three-height forward collision rays are useful prototypes, not a complete capsule/physics/navigation solution. Both room and avatar loading disable frustum culling; profile and revise for VR.
- `src/main.ts:3422`: requestAnimationFrame rendering, no WebXR session integration. First-person desktop movement, crouching and prone mode exist.
- No dedicated automated tests, NPC pathfinding, semantic interaction system, general animation graph, dynamic NPC registry, or media/perception system identified in the archive. No VRMA import path identified. Verify actual model/animation behavior with assets.

## Proposed world architecture

Keep the world subsystem logically isolated from the existing worker. A shared repository with a TypeScript Three.js frontend and a separate world service/API is a reasonable starting proposal, not a final deployment decision. FastAPI is already planned for the worker and could host an authenticated world API or route to a separate world process. Retain the option of separate deployment. NPC cognition may be decentralized; authoritative state, shared-object arbitration, validation and action scheduling must remain coherent. External NPC controllers should depend on interfaces rather than the implementation of the renderer or the existing SSH worker.

- World service: entity registry, semantic scene state, capability discovery, action validation, scheduling, reservations, snapshots and results.
- NPC manager: dynamic stable entity IDs; independent model, animation, emotion, speech, navigation and task state; explicit resource ownership and cancellation.
- Client: rendering, asset loading, frame-time animation/IK, audio clocks, local camera and XR input; report real completion and errors to the world service. Define authority for physics/navigation and local input before implementation; avoid competing writers.
- Controller adapters: local or remote LLMs, deterministic scripted agents and external services. They receive observations and issue semantic actions, not raw bone commands or arbitrary code. An LLM is not the authorization authority.
- Settings/debug UI: independent model, pose, outfit, lighting, room and calibration controls. Keep the manual tools usable without an LLM.

Suggested layout: `viewer/src/{avatar,animation,audio,npc,environment,interaction,media,perception,player,xr,network,ui}`, `backend/world/`, `schemas/`, `tests/`. These are potential module boundaries, not instructions to refactor everything on import.

## Animation library and transitions

The existing import paths support embedded GLTF animation clips, Unity humanoid muscle curves and blendshape curves, sampled static poses and procedural idle motion. Preserve these paths and their calibration tools. Verify VRM 0/1 behavior, skeleton retargeting, expression mapping and foot/hand contacts against real models.

Introduce a manifest per animation: stable ID, asset ID, human-readable description, tags, category, pose versus motion, loop, duration, entry/exit posture, explicit allowed transitions, anchor requirements, root-motion policy, look-at/speech permissions, idle overlays and blend duration. Discover available animations from the manifest, not hardcoded names. Example (proposed data):

```json
{
  "id": "sit_chair_relaxed",
  "asset_id": "sit_chair_relaxed",
  "category": "sitting",
  "type": "pose",
  "loop": true,
  "entry_state": "sitting",
  "exit_state": "sitting",
  "allowed_transitions": ["sit_chair_upright", "stand_up", "sit_chair_lean_forward"],
  "required_anchor": "chair_seat",
  "movement_allowed": false,
  "look_at_allowed": true,
  "speech_allowed": true,
  "idle_overlay": "breathing",
  "transition_duration_ms": 600
}
```

Use a directed transition graph (standing <-> walking; standing -> sit_down -> sitting -> stand_up -> standing; sitting <-> compatible seated variants). Add transitions for kneeling, lying and leaning as supported by assets. Static poses can be blended using quaternion interpolation, but interpolation cannot guarantee collision-free motion or planted feet. Distinguish real transition clips from synthesized transitions; use contact IK, root alignment and fallback paths. Reject unavailable transitions or explicitly plan a valid route. Layer body motion, gaze, expressions, lip sync, breathing and IK with clear priority rules. Exporting one Unity pose is not a substitute for exporting complete walking animations.

## Speech and audio

Reuse available explicit viseme cues, character/normalized alignment, forced alignment, text-based estimates and amplitude/frequency-based mouth motion. Prefer time-aligned cues when provided, with audio-clock synchronization; fall back to text or audio analysis. Give each NPC an independent speech channel, utterance ID, playback state and interruption handling. Add a shared mixer and spatial audio (e.g. PositionalAudio/PannerNode). Resolve resource limits and overlapping utterances explicitly. Browser TTS remains a fallback, not the primary multi-speaker engine.

## Environment, navigation and interactions

The existing room loader and saved room/pose placement presets are useful. Extend the room manifest with stable object IDs, model/mesh references, transforms, collision shapes, typed interactions, approach and contact anchors, occupancy and state. Define a single coordinate system, units (suggest meters), transform convention and anchor orientation.

For example, a chair exposes a seat and approach anchor, a television exposes a screen mesh and media actions, and a lamp exposes switch actions. A controller asks to sit at a chair ID; navigation, anchor alignment, occupancy and the animation state machine determine execution. Add NPC navigation (walkable surfaces/navmesh, obstacles, path following, avoidance), robust player collision, object reservation and task progress. Resolve collisions and concurrent claims deterministically; do not allow teleportation as an implicit substitute for navigation. Start with a small scene and a few anchors.

## Media, perception and VR

These are proposed additions, not existing viewer features.

- Media surfaces: controlled local asset IDs, VideoTexture for screen meshes, still-image textures, timed slideshows, playback/pause/seek/stop, audio routing, resource disposal. Account for autoplay, decoding and media permissions. A screen is an ordinary semantic world object.
- Virtual headset inside the world: switch to a dedicated immersive media presentation (flat virtual cinema or 360-degree media). Distinguish this simulated device from the real XR headset and its tracking.
- Perception controller: composable user-visible modes such as blackout, restricted sight, virtual headset view, audio attenuation. Keep simulation and audio independent from a visual blackout. Provide explicit user authorization for player-affecting actions, locally accessible exit/reset and a reliable fallback; agents must not disable these controls.
- WebXR: retain Three.js provisionally; change frame loop to renderer.setAnimationLoop, add XR session lifecycle, separate desktop and tracked camera rigs, controller input, locomotion/teleport, comfort settings and eventually hand/object interaction. Secure-context/browser/device support and actual performance require testing. Do not override physical headtracking for simulated perception effects; use an appropriate render layer. Start with a minimal XR smoke test before committing to the engine for all VR requirements.

## Proposed protocol extension

Do not change the existing SSH protocol or its approval state machine. Define a separate versioned world action namespace. For illustration:

```json
{
  "schema_version": 1,
  "kind": "world_action",
  "request_id": "action-0001",
  "world_id": "world-01",
  "entity_id": "npc-01",
  "action": {
    "type": "play_animation",
    "animation_id": "sit_chair_relaxed",
    "loop": true
  }
}
```

A matching result must originate from the executor, not a controller's claim:

```json
{
  "schema_version": 1,
  "kind": "world_action_result",
  "request_id": "action-0001",
  "entity_id": "npc-01",
  "status": "succeeded",
  "result": {
    "animation_id": "sit_chair_relaxed",
    "state": "sitting"
  }
}
```

Define accepted/started/progress/completed/failed/cancelled events and distinguish completion of a start request from termination of a looping animation or long-running task. Add session/world routing, request deduplication, correlation, ordered entity revisions, deadlines, cancellation, snapshots and reconnect reconciliation. Validate action payloads and capabilities server-side. Do not retry non-idempotent actions blindly after an uncertain result.

Candidate capabilities: speak/stop_speech, look_at, set_expression/set_emotion, play_animation/transition_to/set_pose, move_to/turn_to/follow/stop, interact/sit/stand_up/pick_up/release, set_outfit/set_morph_preset, play_video/show_image/start_slideshow, set_perception_mode/reset_perception, set_light/set_environment, and get_world_state/get_entities/get_capabilities. These are candidates, not implemented commands or an accepted schema.

## Security and separation

Preserve the existing worker security contract in full. World capabilities never imply SSH permission; SSH approval remains immutable, exact-batch and one-time. Do not expose shell, arbitrary scripts, host filesystem or credentials through world actions. Authentication, origin checks, constrained payloads, per-session/entity capability checks, asset allowlists, bounded queues and audit records are required. No arbitrary URL loading from model output; use validated asset references and controlled media retrieval if added. Explicit human approval is not needed for each permitted cosmetic NPC action, but the applicable world-action policy must be agreed and independently enforced before enabling autonomous actions. Player-impacting and sensitive actions need separate user controls. Only actual executor results may be reported as executed. No automatic return through the existing ChatGPT SSH result channel for world events unless a separate policy is agreed.

## Migration sequence and verification

1. Confirm ownership/license, target repo boundaries, interface ownership, protocol and capability policy; retain original archive/hash.
2. Import viewer code with minimal changes on a feature branch after rights are confirmed. Reproduce package-lock install, typecheck and build. Capture baseline with representative VRM 0/1, Unity pose/motion and room fixtures.
3. Separate runtime from developer UI; add authenticated transport, entity routing, execution results, cancellation and reconnection tests. Keep SSH contract regression tests.
4. Replace fixed active slots and global speech/state with dynamic independent NPCs; test overlapping speech, load races, disposal and interruption.
5. Introduce animation manifest and transition planner; test graph validation, unavailable assets, blend/IK contacts and model calibration.
6. Add semantic rooms, anchor interactions, navigation and shared-object arbitration; test competing NPCs, unreachable targets and collision.
7. Add media and perception, including reset/exit and playback failure tests.
8. Add WebXR and physical-device profiling; validate desktop regression, headset tracking, frame budget and comfort.
9. Integrate decentralized NPC controllers and deterministic mocks. Test authorization, malformed events, untrusted asset references, stale state, and independent action ownership before autonomous use.

No source code has been migrated by this document. Design choices still open: deployment topology, authoritative simulation location, navigation/physics library, VR target hardware, asset pipeline and licenses, supported animation formats, concurrency limits, persistence, controller/LLM interfaces and user-facing permission policy. Split future accepted designs into world architecture, NPC, animation, environment, interaction, media, perception, VR and protocol documents as implementation approaches.
