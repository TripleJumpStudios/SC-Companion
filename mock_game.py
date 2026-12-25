"""A stand-in for the game's telemetry service, for --demo and the tests."""
import math
import time
from concurrent import futures

import grpc

from sc.game.telemetry.v1 import api_pb2, types_pb2 as t

PASSPHRASE = "demo-demo-demo"


def add_performance(d, step):
    """Figures that wander a little, as real ones do. The menu has no server."""
    wave = math.sin(time.time() / 3) + 0.5 * math.sin(time.time() * 1.7)
    d.fps = {0: 58, 3: 118, 4: 64}.get(step, 82) + 5 * wave
    d.frame_time_ms = 1000 / d.fps
    d.gpu_ms = d.frame_time_ms * (0.6 if step == 0 else 0.96)
    d.main_thread_ms = d.frame_time_ms * (0.97 if step == 0 else 0.7)
    d.render_thread_ms = d.frame_time_ms * 0.45
    d.vram.used_mb, d.vram.budget_mb = 9100 + step * 150, 11264
    if step != 3:
        d.network.ping_ms, d.network.packet_loss_percent = 48 + 3 * wave, 0.2
        d.network.bits_per_second_in, d.network.bits_per_second_out = 1_240_000, 186_000
        d.server.fps = 21 + 3 * wave
        d.server.min_frame_time_ms, d.server.max_frame_time_ms, d.server.hitch_count = 31, 88, 2
        d.shard_name = "Demo shard 070"


def add_boost(boost, second):
    """Five seconds of boost until it runs out, then locked out while it refills; repeats every 12."""
    second %= 12
    boost.engaged = second < 5
    boost.reserves = 1 - second / 5 if boost.engaged else (second - 5) / 7
    boost.critical = not boost.engaged and boost.reserves < 0.3


def missile_mode(f):
    """The guns stop being ready; the game sends nothing about the missiles themselves."""
    f.actor.state.operator_mode = t.ACTOR_OPERATOR_MODE_MISSILE
    for gun in f.weapons.weapons:
        gun.ready_to_fire = False
    return f


def scene(step):
    """One demo frame: 0 station on foot, 1 quantum travel, 2 landed on a moon, 3 menu, 4 dogfight."""
    f = api_pb2.TelemetryStreamResponse()
    f.header.game_time_unix_ms = int(time.time() * 1000)
    add_performance(f.game.debug, step)
    if step == 3:
        f.game.state = t.GAME_STATE_FRONT_END
        return f
    f.game.state, f.game.game_mode = t.GAME_STATE_IN_GAME, "SC_Default"
    s, v = f.actor.state, f.actor.vitals
    s.player_name, s.uec_balance = "DemoPilot", 1_284_500 + step * 42_000
    for g, cur, top in ((v.health, 100, 100), (v.oxygen, 97, 100), (v.hunger, 61, 100), (v.thirst, 18, 100)):
        g.current, g.max = cur, top
    v.heart_rate = 148 if step == 4 else 74
    v.body_temperature.current, v.body_temperature.max = 36.8, 45
    v.gravity, v.pressure = {0: (1, 1), 2: (0.36, 0.08)}.get(step, (0, 0))
    v.intoxication_level = 2 if step == 0 else 0
    f.actor.environment.external_temperature = 21 if step == 0 else -38
    f.actor.environment.ambient_radiation_rate = 3.2 if step == 2 else 0
    f.actor.environment.breathable_atmosphere = step == 0
    chains = {0: ["Stanton", "Crusader", "Seraphim Station"], 1: ["Stanton"],
              2: ["Stanton", "Crusader", "Daymar", "Shubin Mining Facility SCD-1"],
              4: ["Stanton", "Crusader", "Yela"]}
    for name in chains[step]:
        s.location.hierarchy.add(id=name, display_name=name)
    s.location.jurisdiction.display_name = "Crusader Industries"
    s.location.armistice_zone = step == 0
    s.tracked_contract.revision = 1
    d = s.tracked_contract.details
    d.title, d.giver_name = "Small Cargo Haul to Daymar", "Covalex Shipping"
    d.current_objective.text = "Deliver 3/5 boxes to Shubin Mining Facility SCD-1"
    d.objectives_completed, d.objectives_total = 1, 3
    d.ends_at_unix_ms = int((time.time() + 2730) * 1000)
    if step == 0:
        s.locomotion = t.ACTOR_LOCOMOTION_STATE_ON_FOOT
        return f
    s.locomotion, s.crew_role = t.ACTOR_LOCOMOTION_STATE_SEATED, t.ACTOR_CREW_ROLE_PILOT
    s.operator_mode = t.ACTOR_OPERATOR_MODE_QUANTUM_NAVIGATION if step == 1 else t.ACTOR_OPERATOR_MODE_FLIGHT
    ship = f.vehicle.state
    ship.name = "Drake Cutlass Black"
    i = ship.flight.instruments
    i.hydrogen_fuel, i.quantum_fuel = 0.82, 0.44
    i.boost.reserves = 1
    ship.shields.level, ship.health = 1.0, 0.93
    ship.master_mode.mode = t.VEHICLE_MASTER_MODE_NAVIGATION
    ship.shields.faces.extend([1, 1, 1, 1])
    ship.power.powerplants = ship.power.shield_generators = ship.power.weapons = True
    for name, ready in (("CF-337 Panther Repeater", True), ("CF-337 Panther Repeater", True),
                        ("Tarantula GT-870", False)):
        f.weapons.weapons.add(name=name, is_powered=True, ready_to_fire=ready)
    f.weapons.countermeasures.add(type=1, amount=24)
    f.weapons.countermeasures.add(type=2, amount=6)
    if step == 4:
        i.speed, i.g_meter.current, i.g_meter.max = 412, 6.4, 7.1
        add_boost(i.boost, time.time())
        ship.master_mode.mode = t.VEHICLE_MASTER_MODE_SCM
        s.operator_mode = t.ACTOR_OPERATOR_MODE_COMBAT
        del ship.shields.faces[:]
        ship.shields.faces.extend([0.85, 0.4 + 0.1 * (time.time() % 2), 0.12, 0.7])
        ship.shields.level, ship.health = 0.5, 0.71
        ship.annunciators.misl = t.VehicleAnnunciator.ANNUNCIATOR_STATE_MAJOR_FLASHING
        ship.annunciators.hit = t.VehicleAnnunciator.ANNUNCIATOR_STATE_MAJOR_ON
    elif step == 1:
        i.speed = 98_000_000
        q = ship.quantum_travel
        q.state, q.spool_ratio, q.calibration_ratio = t.QUANTUM_TRAVEL_STATE_TRAVELING, 1, 1
        q.destination.display_name, q.eta_seconds, q.remaining_distance_m = "Daymar", 73, 7.2e9
    else:
        i.altitude = 412
        ship.flight.state.is_landed = True
        ship.flight.state.gear = t.VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED
        ship.quantum_travel.state = t.QUANTUM_TRAVEL_STATE_IDLE
    return f


def serve(frames=None, passphrase=PASSPHRASE, interval=0.05):
    """Start on a free local port; returns (server, address). `frames` is a function yielding frames."""
    def demo():
        start = time.monotonic()
        while True:
            second = (time.monotonic() - start) % 60
            frame = scene((0, 1, 4, 2, 3)[int(second / 12)])
            yield missile_mode(frame) if 31 < second < 36 else frame    # the end of the dogfight

    def stream(_request, context):
        if dict(context.invocation_metadata()).get("authorization") != f"Bearer {passphrase}":
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "wrong passphrase")
        for frame in (frames or demo)():
            if not context.is_active():
                return
            yield frame
            time.sleep(interval)

    handler = grpc.unary_stream_rpc_method_handler(
        stream, request_deserializer=api_pb2.TelemetryStreamRequest.FromString,
        response_serializer=api_pb2.TelemetryStreamResponse.SerializeToString)
    server = grpc.server(futures.ThreadPoolExecutor(4))
    server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(
        "sc.game.telemetry.v1.GameTelemetryService", {"TelemetryStream": handler}),))
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    return server, f"127.0.0.1:{port}"
