#!/usr/bin/env python3
"""Tests for the bot service's offline parts: which sessions get bots (daemon.Planner), the
stage data file (stagefile.py) and the service's configuration. No server or game needed.

    python test_server.py
    INKWELL_TEST_DB=postgres://user:pw@127.0.0.1:5432/splatoon python test_server.py   # also the SQL
"""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import daemon, stagefile

BOTS = {901, 902, 903, 904, 905, 906, 907, 908}


def row(gid=7, host=1, parts=(1,), open=True, max=8, mode=0, system=1, attribs=(0, 80, 0, 0, 395316882, 0), password=False):
    return {'gid': gid, 'host': host, 'max': max, 'participants': list(parts), 'open': open, 'game_mode': mode,
            'system_type': system, 'attribs': list(attribs), 'password': password}


def planner(**env):
    return daemon.Planner(daemon.Config({k: str(v) for k, v in env.items()}))


class PlannerTest(unittest.TestCase):
    def test_waits_then_fills_to_four(self):
        p = planner()
        self.assertEqual(p.decide([row()], BOTS, {}, 0), ({}, {}))
        self.assertEqual(p.decide([row()], BOTS, {}, 19.9), ({}, {}))
        self.assertEqual(p.decide([row()], BOTS, {}, 20), ({7: 3}, {}))
        # the bots are on their way, then listed: nothing more to do
        self.assertEqual(p.decide([row()], BOTS, {7: 3}, 22), ({}, {}))
        self.assertEqual(p.decide([row(parts=(901, 902, 903, 1))], BOTS, {7: 3}, 30), ({}, {}))

    def test_two_humans_get_two_bots(self):
        p = planner()
        p.decide([row(parts=(1, 2))], BOTS, {}, 0)
        self.assertEqual(p.decide([row(parts=(1, 2))], BOTS, {}, 25)[0], {7: 2})

    def test_a_human_joining_restarts_the_wait(self):
        p = planner()
        p.decide([row()], BOTS, {}, 0)
        self.assertEqual(p.decide([row(parts=(1, 2))], BOTS, {}, 15)[0], {})
        self.assertEqual(p.decide([row(parts=(1, 2))], BOTS, {}, 30)[0], {})
        self.assertEqual(p.decide([row(parts=(1, 2))], BOTS, {}, 35)[0], {7: 2})

    def test_full_enough_sessions_get_none(self):
        p = planner()
        r = row(parts=(1, 2, 3, 4))
        p.decide([r], BOTS, {}, 0)
        self.assertEqual(p.decide([r], BOTS, {}, 100), ({}, {}))

    def test_fill_to_and_delay_from_the_environment(self):
        p = planner(INKWELL_BOT_FILL_TO=8, INKWELL_BOT_FILL_DELAY=5)
        p.decide([row()], BOTS, {}, 0)
        self.assertEqual(p.decide([row()], BOTS, {}, 5)[0], {7: 7})
        self.assertEqual(planner(INKWELL_BOT_FILL_TO=20).cfg.fill_to, 8)
        p = planner(INKWELL_BOT_FILL_TO=8)
        p.decide([row(max=6)], BOTS, {}, 0)
        self.assertEqual(p.decide([row(max=6)], BOTS, {}, 30)[0], {7: 5})

    def test_only_open_regular_battles_hosted_by_a_human(self):
        for bad in (row(open=False), row(mode=2), row(system=2), row(attribs=(1, 80, 0, 0, 395316882, 0)),
                    row(attribs=(0, 80, 0)), row(password=True), row(host=901, parts=(901, 1)), row(host=5, parts=(1,))):
            p = planner()
            p.decide([bad], BOTS, {}, 0)
            self.assertEqual(p.decide([bad], BOTS, {}, 100), ({}, {}), bad)
        # attributes 1 and 4 are not compared, as in the server's own search
        p = planner()
        ok = row(attribs=(0, 81, 0, 0, 1, 0))
        p.decide([ok], BOTS, {}, 0)
        self.assertEqual(p.decide([ok], BOTS, {}, 100)[0], {7: 3})

    def test_global_limit_is_shared(self):
        p = planner(INKWELL_BOT_MAX=4)
        rows = [row(gid=1), row(gid=2, host=2, parts=(2,))]
        p.decide(rows, BOTS, {}, 0)
        self.assertEqual(p.decide(rows, BOTS, {}, 30)[0], {1: 3, 2: 1})
        self.assertEqual(p.decide(rows, BOTS, {1: 3, 2: 1}, 40)[0], {})
        # `free` (accounts left) wins over the limit
        p = planner()
        p.decide([row()], BOTS, {}, 0)
        self.assertEqual(p.decide([row()], BOTS, {}, 30, free=2)[0], {7: 2})

    def test_no_more_bots_once_a_human_joins_after_them(self):
        p = planner()
        p.decide([row()], BOTS, {}, 0)
        p.decide([row()], BOTS, {}, 20)
        # a bot dropped out and a second human came: the hole is not filled
        r = row(parts=(1, 901, 2))
        self.assertEqual(p.decide([r], BOTS, {7: 1}, 40), ({}, {}))
        self.assertEqual(p.decide([r], BOTS, {7: 1}, 400), ({}, {}))
        # even after that human has left again
        self.assertEqual(p.decide([row(parts=(1, 901))], BOTS, {7: 1}, 500), ({}, {}))

    def test_a_dropped_bot_is_replaced_while_only_the_first_humans_are_there(self):
        p = planner()
        p.decide([row()], BOTS, {}, 0)
        p.decide([row()], BOTS, {}, 20)
        self.assertEqual(p.decide([row(parts=(1, 901, 902))], BOTS, {7: 2}, 40)[0], {7: 1})

    def test_a_human_leaving_keeps_the_bots(self):
        p = planner()
        p.decide([row(parts=(1, 2))], BOTS, {}, 0)
        p.decide([row(parts=(1, 2))], BOTS, {}, 20)
        self.assertEqual(p.decide([row(parts=(1, 901, 902))], BOTS, {7: 2}, 40), ({7: 1}, {}))

    def test_bots_leave_with_the_host(self):
        p = planner()
        p.decide([row(parts=(1, 2))], BOTS, {}, 0)
        p.decide([row(parts=(1, 2))], BOTS, {}, 20)
        # the host left; the server made the other human host
        r = row(host=2, parts=(2, 901, 902))
        self.assertEqual(p.decide([r], BOTS, {7: 2}, 30), ({}, {7: 'the host left'}))
        # and that session gets no bots again
        self.assertEqual(p.decide([row(host=2, parts=(2,))], BOTS, {}, 300), ({}, {}))
        # the server made a bot host
        p = planner()
        p.decide([row()], BOTS, {}, 0); p.decide([row()], BOTS, {}, 20)
        self.assertEqual(p.decide([row(host=901, parts=(901, 902, 903))], BOTS, {7: 3}, 30)[1], {7: 'the host left'})

    def test_bots_leave_when_the_session_is_gone(self):
        p = planner()
        p.decide([row()], BOTS, {}, 0); p.decide([row()], BOTS, {}, 20)
        self.assertEqual(p.decide([], BOTS, {7: 3}, 30), ({}, {7: 'the session is gone'}))
        self.assertEqual(p.decide([], BOTS, {}, 31), ({}, {}))
        self.assertEqual(p.tracks, {})

    def test_stale_bots_of_an_earlier_run_block_filling(self):
        p = planner()
        r = row(parts=(1, 901))
        p.decide([r], BOTS, {}, 0)
        self.assertEqual(p.decide([r], BOTS, {}, 100), ({}, {}))
        self.assertEqual(p.decide([row()], BOTS, {}, 101)[0], {7: 3})

    def test_failures_and_missing_stage_stop_the_filling(self):
        p = planner()
        p.decide([row()], BOTS, {}, 0)
        for _ in range(daemon.MAX_FAILURES): p.failed(7)
        self.assertEqual(p.decide([row()], BOTS, {}, 100), ({}, {}))
        p = planner()
        p.decide([row()], BOTS, {}, 0); p.decide([row()], BOTS, {}, 20)
        p.give_up(7, 'no stage data for Fld_X')
        self.assertEqual(p.decide([row()], BOTS, {}, 100), ({}, {}))

    def test_duplicate_pids_count_once(self):
        p = planner()
        r = row(parts=(1, 1))
        p.decide([r], BOTS, {}, 0)
        self.assertEqual(p.decide([r], BOTS, {}, 20)[0], {7: 3})


class LateJoinerTest(unittest.TestCase):
    """A player who joins a lobby the bots are in already (peer.Peer; seen live, NOTES-server.md)."""
    def peer(self):
        import asyncio, peer, pia
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop); self.addCleanup(loop.close)
        sent = []
        class Hub:
            def sendto(self, b, addr): sent.append((addr, pia.parse_packet(b)[1][0]))
        mine = dict(pid=901, rvcid=5, natm=1, natf=2)
        p = peer.Peer(key=b'k' * 32, gid=7, name='Inky', public=dict(mine, addr='203.0.113.1', port=10324, type=3),
                      private=dict(mine, addr='172.28.0.6', port=7000, type=0), host_addrs=[('198.51.100.1', 1000)],
                      log=lambda m: None, hub=Hub())
        p.remote_only = True; p.state = 'mesh'; p.index = 1
        return p, sent, pia

    def test_probes_where_the_joiners_own_probe_came_from(self):
        p, sent, pia = self.peer()
        # NEX InitiateProbe with the joiner's LAN address: no use to a bot on the server, nothing sent,
        # but the station is known
        p.probe(23, 2, ('192.168.0.132', 61853))
        self.assertEqual(sent, [])
        link = p.find_link(23)
        self.assertEqual((link.state, link.addrs), ('wait', []))
        # then with its public station URL, which is its NEX socket: probed, but nothing listens there
        p.probe(23, 2, ('198.51.100.9', 58430))
        self.assertEqual([a for a, m in sent], [('198.51.100.9', 58430)] * 2)
        del sent[:]
        # its own probe comes from its Pia socket: answered, and probed there
        src = ('198.51.100.9', 61853)
        p.on_nat(pia.build_nat_probe(23, False, 1234), 1, src, None)
        self.assertEqual([(a, m['ptype'], m['port']) for a, m in sent], [(src, pia.NAT, 2)] + [(src, pia.NAT, 1)] * 2)
        self.assertEqual(link.addrs[0], src)
        # no answer: a few more tries, then it stops
        del sent[:]
        for i in range(1, 40): p.pump_link(link, p.now() + i * 0.25)
        self.assertEqual([(a, m['port']) for a, m in sent], [(src, 1)] * 8)
        # its answer ends the probing; the joiner sends its connect request next
        link.reprobe = [0, 2]; del sent[:]
        p.on_nat(pia.build_nat_probe(23, True, 99), 2, src, None)
        self.assertEqual(link.addr, src)
        p.pump_link(link, p.now() + 1)
        self.assertEqual(sent, [])

    def test_a_station_on_the_bots_own_network_is_probed_at_its_private_address(self):
        p, sent, pia = self.peer()
        p.probe(24, 902, ('172.28.0.6', 7001))
        self.assertEqual([a for a, m in sent], [('172.28.0.6', 7001)] * 2)


class HostLostTest(unittest.TestCase):
    """The host's game dies with a real player and bots in the battle (peer.Peer.host_lost; seen live,
    NOTES-server.md): the bots leave at once and tell the player, instead of going quiet."""
    PLAYER = ('198.51.100.9', 61853)
    HOST = ('198.51.100.1', 1000)

    def peer(self):
        import asyncio, peer, pia
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop); self.addCleanup(loop.close)
        sent = []
        class Hub:
            def sendto(self, b, addr): sent.extend((addr, m) for m in pia.parse_packet(b)[1])
            def remove(self, p): pass
        mine = dict(pid=901, rvcid=5, natm=1, natf=2)
        p = peer.Peer(key=b'k' * 32, gid=7, name='Inky', public=dict(mine, addr='203.0.113.1', port=10324, type=3),
                      private=dict(mine, addr='172.28.0.6', port=7000, type=0), host_addrs=[self.HOST],
                      log=lambda m: None, hub=Hub())
        p.remote_only = True; p.state = 'mesh'; p.index = 1
        h = p.hostlink; h.state, h.addr, h.index, h.rvcid, h.last_rx, h.tx_part = 'up', self.HOST, 0, 1, p.now(), True
        l = p.add_link(23, 2, [self.PLAYER], True)
        l.state, l.addr, l.index, l.last_rx, l.tx_part = 'up', self.PLAYER, 4, p.now(), True
        async def no_wait(what, seconds): return what()
        p._wait = no_wait
        return p, l, sent, pia, loop

    def migration(self, pia):
        return bytes.fromhex('4a0004010000000400000001196ee623')

    def test_a_player_that_lost_the_host_makes_the_bot_leave(self):
        p, l, sent, pia, loop = self.peer()
        p.hostlink.last_rx = p.now() - 4          # the host went quiet 4 s ago
        p.on_mesh(self.migration(pia), 0, {}, l)
        self.assertTrue(p.host_gone)
        loop.run_until_complete(asyncio_sleep(0.01))
        self.assertEqual(p.closed.result(), 'a player lost the host')
        p.flush()                                 # what run() sends at its next tick
        to_player = [(m['ptype'], m['payload'][1:2] if m['ptype'] == pia.CLONE else m['payload'][:1])
                     for a, m in sent if a == self.PLAYER]
        self.assertIn((pia.CLONE, bytes([pia.CL_LEAVE])), to_player)               # clone participation ended
        self.assertIn((pia.STATION, pia.build_disconnect_req()), to_player)        # and disconnected
        self.assertFalse([m for a, m in sent if a == self.HOST and m['ptype'] in (pia.MESH, pia.STATION)])

    def test_a_migration_message_while_the_host_is_heard_is_ignored(self):
        p, l, sent, pia, loop = self.peer()
        p.on_mesh(self.migration(pia), 0, {}, l)
        self.assertFalse(p.leaving or p.closed.done())

    def test_host_silence_alone(self):
        p, l, sent, pia, loop = self.peer()
        p.hostlink.last_rx = p.now() - 10.5
        p.on_tick()
        self.assertTrue(p.host_gone)
        loop.run_until_complete(asyncio_sleep(0.01))
        self.assertEqual(p.closed.result(), 'nothing heard from the host for 10 s')
        # with nobody else in the mesh the bot just closes
        p, l, sent, pia, loop = self.peer()
        p.drop_link(l, 'test')
        p.hostlink.last_rx = p.now() - 10.5
        p.on_tick()
        self.assertEqual(p.closed.result(), 'nothing heard from the host for 10 s')


class SharedPortTest(unittest.TestCase):
    """Bots of two sessions on one UDP port (daemon: least used port, so from the 8th bot on):
    peer.Hub hands each packet to the peer whose session key signs it."""
    def test_packets_go_to_the_bot_of_their_session(self):
        import asyncio, peer, pia
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop); self.addCleanup(loop.close)
        hub = peer.Hub()
        got = {}
        peers = {}
        for gid, key, rvcid in ((7, b'a' * 32, 5), (8, b'b' * 32, 6)):
            mine = dict(pid=900 + gid, rvcid=rvcid, natm=1, natf=2)
            p = peer.Peer(key=key, gid=gid, name='Inky', public=dict(mine, addr='203.0.113.1', port=10324, type=3),
                          private=dict(mine, addr='172.28.0.6', port=7000, type=0), host_addrs=[('198.51.100.%d' % gid, 1000)],
                          log=lambda m: None)
            p.receive = (lambda g: lambda b, addr, hdr, msgs: got.setdefault(g, []).append(addr))(gid)
            hub.add(p); peers[gid] = p
        for gid, key in ((7, b'a' * 32), (8, b'b' * 32), (8, b'b' * 32)):
            m = pia.build_message(pia.NAT, 1, pia.build_nat_probe(40 + gid, False, 1), 0xfd, 40 + gid, 0, 8)
            hub.datagram_received(pia.build_packet([m], key, 1, 0, 0, 0), ('198.51.100.%d' % gid, 1000))
        hub.datagram_received(pia.build_packet([m], b'c' * 32, 1, 0, 0, 0), ('198.51.100.9', 1000))  # neither session
        self.assertEqual(got, {7: [('198.51.100.7', 1000)], 8: [('198.51.100.8', 1000)] * 2})


def asyncio_sleep(t):
    import asyncio
    return asyncio.sleep(t)


class ConfigTest(unittest.TestCase):
    def test_switch(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(daemon.Config({'INKWELL_BOT_DIR': d}).enabled())
            self.assertTrue(daemon.Config({'INKWELL_BOT_DIR': d, 'INKWELL_BOTS': 'on'}).enabled())
            open(os.path.join(d, 'enabled'), 'w').close()
            self.assertTrue(daemon.Config({'INKWELL_BOT_DIR': d}).enabled())
            self.assertFalse(daemon.Config({'INKWELL_BOT_DIR': d, 'INKWELL_BOTS': '0'}).enabled())

    def test_port_map(self):
        with tempfile.NamedTemporaryFile('w', suffix='.ports') as f:
            f.write('7000 41234\n7001 41240\n\nrubbish\n'); f.flush()
            self.assertEqual(daemon.read_port_map(f.name), {7000: 41234, 7001: 41240})
        self.assertEqual(daemon.read_port_map('/nonexistent/ports'), {})

    def test_service_reports_what_is_missing(self):
        with tempfile.TemporaryDirectory() as d:
            s = daemon.Service(daemon.Config({'INKWELL_BOT_DIR': d, 'INKWELL_BOT_PORT_MAP': d + '/ports', 'INKWELL_BOT_STATUS': d + '/status'}))
            self.assertIn('switched off', s.ready())
            open(os.path.join(d, 'enabled'), 'w').close()
            s.load_stages()
            self.assertIn('no stage data', s.ready())
            s.write_status()
            self.assertTrue(os.path.exists(d + '/status'))


def floor(size=100.0, y=3.0, flags=0x40):
    a, b, c, e = (-size, y, -size), (size, y, -size), (size, y, size), (-size, y, size)
    return [(a, c, b, (0.0, 1.0, 0.0), flags), (a, e, c, (0.0, 1.0, 0.0), flags),
            ((0.0, 0.0, 50.0), (0.0, 40.0, 50.0), (30.0, 0.0, 50.0), (0.0, 0.0, 1.0), 0x1)]      # and a wall


class StageFileTest(unittest.TestCase):
    def test_round_trip(self):
        resp = [{'team': 0, 'pos': (10.0, 3.0, -80.5), 'rot_y': 90.0}, {'team': 1, 'pos': (-10.0, 3.0, 80.5), 'rot_y': -90.0}]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.bin')
            stagefile.write(path, {'Fld_Test00': (floor(), resp), 'Fld_Other00': (floor(50.0, 7.5, 0), [])})
            f = stagefile.StageFile(path)
            self.assertEqual(f.names, ['Fld_Other00', 'Fld_Test00'])
            self.assertEqual(f.respawns['Fld_Test00'], resp)
            st = f.stage('Fld_Test00')
            self.assertEqual(len(st.triangles), 3)
            for got, want in zip(st.triangles, floor()):
                self.assertEqual(got[:3], want[:3]); self.assertEqual(got[3][1], want[3][1]); self.assertEqual(got[4], want[4])
            self.assertEqual(st.ground.floor_below(5.0, 10.0, 5.0), (3.0, 0x40))
            self.assertEqual(len(st.ground.walls), 1)
            self.assertTrue(st.ground.blocked((10.0, 10.0, 40.0), (10.0, 10.0, 60.0)))
            self.assertEqual(f.stage('Fld_Other00').ground.floor_below(0.0, 10.0, 0.0), (7.5, 0))

    def test_rejects_other_files(self):
        with tempfile.NamedTemporaryFile(suffix='.bin') as t:
            t.write(b'not a stage file at all'); t.flush()
            self.assertRaises(ValueError, stagefile.StageFile, t.name)

    def test_store_and_walk_grid(self):
        import asyncio, bot
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.bin')
            stagefile.write(path, {'Fld_Test00': (floor(), [{'team': 0, 'pos': (0.0, 3.0, 0.0), 'rot_y': 0.0}])})
            store = bot.FileStageStore(path, log=lambda m: None)
            self.assertTrue(store.has('Fld_Test00')); self.assertFalse(store.has('Fld_Pivot00'))
            async def load():
                store.want('Fld_Test00'); store.want('Fld_Nope00')
                await store.loading['Fld_Test00']
            loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
            loop.run_until_complete(load()); loop.run_until_complete(asyncio.sleep(0)); loop.close()
            st, base, paint = store.get('Fld_Test00')
            # two bots share the grid and each has its own spawn
            g1 = bot.SafeGrid(base, st.ground, paint, (0.0, 3.0, 0.0)); g2 = bot.SafeGrid(base, st.ground, paint, (50.0, 3.0, 50.0))
            self.assertIs(g1.nodes, g2.nodes)
            n = g1.nearest(0.0, 3.0, 0.0)
            self.assertTrue(g1.ok(n)); self.assertTrue(list(g1.neighbours(n)))
            self.assertTrue(g1.path(n, g1.nearest(80.0, 3.0, 80.0)))
            # an ink patch (x, y, z, radius) off the grid: the walker heads for the nearest cell it can reach
            import brain
            w = brain.Walker(g1, {}, (0.0, 3.0, 0.0))
            self.assertTrue(w.go_to((5000.0, 3.0, 5000.0, 12.0))); self.assertTrue(w.path)
            # a bot told to leave unknown stages does so
            o = bot.options(leave_unknown_stage=True)
            loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
            app = bot.BotApp(o, None, lambda m: None, store)
            app.want_stage('Fld_Pivot00')
            self.assertEqual(app.missing_stage, 'Fld_Pivot00'); self.assertTrue(app.done.is_set())
            loop.close()

    @unittest.skipUnless(os.environ.get('INKWELL_TEST_STAGES'), 'set INKWELL_TEST_STAGES to a real stage file')
    def test_real_file_has_every_stage(self):
        import bot
        f = stagefile.StageFile(os.environ['INKWELL_TEST_STAGES'])
        self.assertEqual(set(f.names), set(bot.STAGE_IDS.values()))
        for name in f.names:
            teams = {r['team'] for r in f.respawns[name]}
            self.assertEqual(teams, {0, 1}, name)
        st = f.stage('Fld_Pivot00')
        for r in st.respawns:
            self.assertIsNotNone(st.ground.floor_below(r['pos'][0], r['pos'][1] + 5, r['pos'][2]))


@unittest.skipUnless(os.environ.get('INKWELL_TEST_DB'), 'set INKWELL_TEST_DB to a scratch Postgres database')
class DatabaseTest(unittest.TestCase):
    """The real query against the server's table definitions (nex-protocols-common-go 2.0.6)."""
    def test_sessions_query(self):
        import pg8000.native, urllib.parse
        uri = os.environ['INKWELL_TEST_DB']
        u = urllib.parse.urlsplit(uri)
        c = pg8000.native.Connection(user=u.username, password=u.password, host=u.hostname, port=u.port or 5432, database=u.path.lstrip('/'))
        c.run('DROP SCHEMA IF EXISTS matchmaking CASCADE'); c.run('CREATE SCHEMA matchmaking')
        c.run('''CREATE TABLE matchmaking.gatherings (id bigserial PRIMARY KEY, owner_pid numeric(10), host_pid numeric(10),
            min_participants integer, max_participants integer, participation_policy bigint, policy_argument bigint, flags bigint,
            state bigint, description text, registered boolean NOT NULL DEFAULT true, type text NOT NULL DEFAULT '',
            started_time timestamp, participants numeric(10)[] NOT NULL DEFAULT array[]::numeric(10)[])''')
        c.run('''CREATE TABLE matchmaking.matchmake_sessions (id bigserial PRIMARY KEY, game_mode bigint, attribs bigint[],
            open_participation boolean, matchmake_system_type bigint, application_buffer bytea, flags bigint, state bigint,
            progress_score smallint, session_key bytea, option_zero bigint, matchmake_param bytea, user_password text,
            refer_gid bigint, user_password_enabled boolean, system_password_enabled boolean, codeword text,
            system_password text NOT NULL DEFAULT '')''')
        def add(gid, host, parts, registered=True, open=True, kind='MatchmakeSession'):
            c.run("INSERT INTO matchmaking.gatherings (id, owner_pid, host_pid, min_participants, max_participants, participation_policy,"
                  " policy_argument, flags, state, description, registered, type, started_time, participants) VALUES"
                  " (:g, :h, :h, 1, 8, 95, 0, 2576, 0, '', :r, :k, now(), CAST(:p AS numeric(10)[]))", g=gid, h=host, r=registered, k=kind, p=parts)
            c.run("INSERT INTO matchmaking.matchmake_sessions (id, game_mode, attribs, open_participation, matchmake_system_type,"
                  " user_password_enabled, system_password_enabled, codeword) VALUES (:g, 0, CAST(:a AS bigint[]), :o, 1, false, false, '')",
                  g=gid, a=[0, 80, 0, 0, 395316882, 0], o=open)
        add(21, 1410292074, [1410292074])
        add(22, 1500000001, [1055546129, 1500000001], open=False)
        add(23, 1600000001, [1600000001], registered=False)
        db = daemon.Database(uri)
        rows = db.sessions()
        self.assertEqual(rows, [
            row(gid=21, host=1410292074, parts=(1410292074,)),
            row(gid=22, host=1500000001, parts=(1055546129, 1500000001), open=False)])
        self.assertRaises(Exception, db.con.run, "UPDATE matchmaking.gatherings SET registered=false")     # read only
        p = planner()
        p.decide(rows, {1055546129}, {}, 0)
        self.assertEqual(p.decide(rows, {1055546129}, {}, 20)[0], {21: 3})
        c.run('DROP SCHEMA matchmaking CASCADE'); c.close()
        self.assertRaises(Exception, daemon.Database(uri).sessions)


if __name__ == '__main__':
    unittest.main()
