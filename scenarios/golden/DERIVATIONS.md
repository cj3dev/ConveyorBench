# Golden micro-scenarios: hand derivations

Hand derivations for every golden in this directory, written from `docs/spec/03-simulation-model.md`
(sections 3.1-3.8 and 10), `docs/spec/04-controller-api.md` (sections 5-7) and
`schemas/conveyorbench-0.1.schema.json` only. No engine or validator code was read.

Notation: `1@s1[0]` = item 1 on segment s1, slot 0 (slot L-1 is the head). `q(IN1)=[2,3]` = dock queue,
head first. `bin(C_A)=[1]` = chute bin in entry order. `rr=k` = round-robin pointer (index of the last input
that transferred, -1 initially). "After t" is the state after all eight phases of tick t. Every item is
`STANDARD`, `hazmat=false`, `weight=L`, `due_truck=0` unless the table says otherwise.

Reading of the rules applied throughout (each is also a trap in at least one golden):

- Phase order inside a tick: events (ends, starts, truck updates, announcements, arrivals by id) -> observe ->
  decide -> apply actions -> transport -> departures -> safety -> record. Actions at tick t take effect in tick t.
- Transport: wants are computed from the start-of-tick state; a merge output has exactly one winner chosen
  before movement is evaluated; `moves(x)` iff target is a bin with room, or was empty at the start of the
  tick, or its occupant moves (chains, including closed cycles, move together).
- Round-robin: scan inputs in layout order starting after `rr`; the first claimant wins; `rr` moves to the
  winner's index only if the winner actually moves.
- A non-RUNNING segment freezes its items, including an item at its head slot, and nothing enters it.
- A chute accepts the head of its feed segment iff status OK and fill < capacity. A missort is classified at
  bin entry. A truck at tick t loads after transport of tick t; missorted items leave as MANUAL.
- Arrivals into a full queue are REFUSED in phase 1, before transport drains the queue head.

## G-001 merge-rr-pointer (03 s3.3 steps 2-3)

Layout: IN1-s1(1), IN2-s2(1), IN3-s3(1) -> M1 [s1,s2,s3] -> s4(2) -> C_A (D_A, cap 10). Truck (D_A,0)@10. H=12.
Arrivals: t0 1@IN1, 2@IN3; t1 3@IN1; t3 4@IN2. Chute block e1 on C_A [3,4).

| t | events / notes | transport result | rr |
| --- | --- | --- | --- |
| 0 | arr 1,2 | 1@s1[0], 2@s3[0] | -1 |
| 1 | arr 3 -> q(IN1)=[3] | claimants s1(1), s3(2); scan from 0: s1 wins -> 1@s4[0]; 3 follows into s1[0] (chain through the vacated cell); 2 waits | 0 |
| 2 | | 1@s4[1]; claimants s1(3), s3(2); scan from 1: s2 none, s3 -> 2 wins -> 2@s4[0] (occupant 1 moves); 3 waits | 2 |
| 3 | block start; arr 4 -> 4@s2[0] | 1 at head, chute BLOCKED -> none; 2 blocked by 1; sole claimant s1(3) (4 is still in q(IN2) at the start of the tick: its transfer this tick is the induction into s2[0]); scan from 0 (wrap): s1 wins but s4[0]'s occupant 2 does not move -> nothing crosses the merge; rr unchanged | 2 |
| 4 | block end | 1 -> bin; 2@s4[1]; claimants s1(3), s2(4); scan from 0: s1 wins -> 3@s4[0]; 4 waits | 0 |
| 5 | | 2 -> bin; 3@s4[1]; claimant s2(4) -> 4@s4[0] | 1 |
| 6 | | 3 -> bin; 4@s4[1] | |
| 7 | | 4 -> bin (fill 4) | |
| 10 | truck (D_A,0) | 1,2,3,4 ON_TIME | |

Trap pinned by "after 4: 3@s4[0]": with a pointer that advances on the blocked winner (rr=0 after tick 3),
tick 4 scans from s2 and item 4 wins instead. The block is one tick long on purpose: with three inputs, two or
three blocked ticks would let the wrong pointer wrap back to s1 by coincidence. "After 2: 2@s4[0]" fails under
layout-order arbitration (3 would win) and under strict turn-taking (nobody wins while s2 is empty).
End: arrived 4, on_time 4.

## G-002 merge-priority (03 s3.3 step 2; 04 s6 merge_policy)

Layout: IN1-s1(1), IN2-s2(1) -> M1 [s1,s2] -> s3(1) -> C_A (cap 10). Truck (D_A,0)@12. H=14.
Arrivals: t0 1@IN1, 2@IN2, 3@IN2; t1 4@IN1; t6 5@IN1, 6@IN2. Script: t0 PRIORITY [s2,s1]; t6 PRIORITY [s1,s2].

| t | notes | result |
| --- | --- | --- |
| 0 | policy [s2,s1] | 1@s1[0]; 2@s2[0]; q(IN2)=[3] |
| 1 | arr 4 -> q(IN1)=[4] | claimants s1(1), s2(2): s2 first -> 2@s3[0]; 3@s2[0]; 1 waits; 4 stays queued (s1[0] occupant does not move) |
| 2 | | 2 -> bin; claimants s1(1), s2(3): 3 wins -> 3@s3[0]; 1 waits again; 4 queued |
| 3 | | 3 -> bin; only s1 claims -> 1@s3[0]; 4@s1[0] |
| 4 | | 1 -> bin; 4@s3[0] |
| 5 | | 4 -> bin |
| 6 | policy [s1,s2]; arr 5,6 | 5@s1[0]; 6@s2[0] |
| 7 | | claimants s1(5), s2(6): s1 first -> 5@s3[0]; 6 waits |
| 8 | | 5 -> bin; 6@s3[0] |
| 9 | | 6 -> bin |
| 12 | truck | 1..6 ON_TIME |

Trap pinned by "after 2: 3@s3[0], 1@s1[0]": round-robin would hand tick 2 to item 1. End: arrived 6, on_time 6.

## G-003 merge-chain (03 s10 worked example, verbatim)

Layout: IN1-s1(2), IN2-s2(2) -> M1 [s1,s2] -> s3(2) -> DV1 exits [s4(1)->C_B, s5(1)->C_A], default 0.
Trucks (D_A,0)@8, (D_B,0)@9. H=10. Arrivals t0: 1@IN1 dest D_A, 2@IN2 dest D_B. Script t4: route(1,DV1,1).

| t | result |
| --- | --- |
| 0 | 1@s1[0], 2@s2[0] |
| 1 | 1@s1[1], 2@s2[1] |
| 2 | both claim s3[0]; rr=-1 -> s1 wins: 1@s3[0]; 2 waits |
| 3 | 1@s3[1]; s3[0] was occupied but its occupant moves -> 2@s3[0] (chain) |
| 4 | route(1,DV1,1): 1@s5[0] (DIVERT:ITEM); 2@s3[1] |
| 5 | 1 -> bin C_A (OK); 2 takes default exit 0: 2@s4[0] (DIVERT:DEFAULT) |
| 6 | 2 -> bin C_B |
| 8 | (D_A,0): 1 ON_TIME |
| 9 | (D_B,0): 2 ON_TIME |

End: arrived 2, on_time 2.

## G-004 loop-rotation (03 s3.3 step 3 cycle; s3.1 rule 4)

Layout: IN1-s1(1) -> M1 [s3,s1] -> s2(2) -> DV1 exits [s3(1)->M1, s4(1)->C_A], default 0. Loop cells:
s2[0], s2[1], s3[0]. Truck (D_A,0)@12. H=14. Arrivals t0: 1,2,3@IN1. Script t8: route(1,DV1,1).

| t | result | rr |
| --- | --- | --- |
| 0 | 1@s1[0]; q=[2,3] | -1 |
| 1 | s1 only claimant -> 1@s2[0]; 2@s1[0]; q=[3] | 1 |
| 2 | 1@s2[1]; 2@s2[0]; 3@s1[0] | 1 |
| 3 | 1 at head, DEFAULT -> 1@s3[0]; 2@s2[1]; 3@s2[0] (s3 had no claimant at start). Loop full | 1 |
| 4 | only s3 claims; chain `1->s2[0](3)->s2[1](2)->s3[0](1)` closes -> all rotate: 1@s2[0], 3@s2[1], 2@s3[0] | 0 |
| 5 | rotate: 2@s2[0], 1@s2[1], 3@s3[0] | 0 |
| 6 | rotate: 3@s2[0], 2@s2[1], 1@s3[0] | 0 |
| 7 | rotate: 1@s2[0], 3@s2[1], 2@s3[0] (period 3) | 0 |
| 8 | route(1,DV1,1); rotate: 2@s2[0], 1@s2[1], 3@s3[0] | 0 |
| 9 | 1 at head, ITEM exit 1 -> 1@s4[0]; 2@s2[1]; 3@s2[0] (MERGE) | 0 |
| 10 | 1 -> bin; 2 -> s3[0] (DEFAULT); 3@s2[1] | |
| 11 | 3 wants s3[0], occupant 2 moves to the empty s2[0] -> 2@s2[0], 3@s3[0] | |
| 12 | truck: 1 ON_TIME; 2@s2[1], 3@s2[0] | |
| 13 | 2@s3[0], 3@s2[1] | |

Trap: a DFS that reports "blocked" on a closed cycle freezes the loop at the tick-3 state. End: arrived 3,
on_time 1 (2 and 3 are undelivered in the loop).

## G-005 blocked-head (03 s3.3 step 1 CHUTE; s3.5)

Layout: IN1-s1(3)->C_A; IN2-s2(3)->C_B. Trucks both @10. H=12. Arrivals: 1@IN1 t0, 2@IN1 t1, 3@IN1 t2,
4@IN2 t2. Chute block e1 on C_A [3,6).

| t | result |
| --- | --- |
| 0 | 1@s1[0] |
| 1 | 1@s1[1], 2@s1[0] |
| 2 | 1@s1[2], 2@s1[1], 3@s1[0]; 4@s2[0] |
| 3 | block: 1 none; 2, 3 blocked behind it; 4@s2[1] |
| 4 | same; 4@s2[2] |
| 5 | same; 4 -> bin C_B |
| 6 | block ends: 1 -> bin C_A, 2@s1[2], 3@s1[1] in one tick |
| 7 | 2 -> bin, 3@s1[2] |
| 8 | 3 -> bin |
| 10 | 1,2,3,4 ON_TIME |

End: arrived 4, on_time 4.

## G-006 chain-block (03 s3.3 step 3 chain; step 1 INDUCT)

Layout: IN1(cap 10)-s1(1), IN2-s2(1) -> M1 [s1,s2] -> s3(3) -> C_A (cap 8). Truck @11. H=13.
Arrivals at IN1: t0 1,2; t1 3,4; t2 5,6.

| t | result |
| --- | --- |
| 0 | 1@s1[0]; q=[2] |
| 1 | arr 3,4 -> q=[2,3,4]; 1@s3[0]; 2@s1[0]; q=[3,4] |
| 2 | arr 5,6 -> q=[3,4,5,6]; 1@s3[1], 2@s3[0], 3@s1[0]; q=[4,5,6] |
| 3 | 1@s3[2], 2@s3[1], 3@s3[0], 4@s1[0]; q=[5,6] |
| 4 | 1 -> bin; 2@s3[2]; 3@s3[1]; 4@s3[0] (MERGE); 5@s1[0] (INDUCT); q=[6]. Five cells move in one tick |
| 5 | 2 -> bin; 3@s3[2]; 4@s3[1]; 5@s3[0]; 6@s1[0]; q=[] |
| 6 | 3 -> bin; 4@s3[2]; 5@s3[1]; 6@s3[0] |
| 7 | 4 -> bin; 5@s3[2]; 6@s3[1] |
| 8 | 5 -> bin; 6@s3[2] |
| 9 | 6 -> bin |
| 11 | 1..6 ON_TIME |

End: arrived 6, on_time 6.

## G-007 divert-precedence (03 s3.4)

Layout: IN1-s1(1) -> DV1 exits [s2(1)->C_A, s3(1)->C_B, s4(1)->C_C], default 0. Trucks all @10. H=12.
Arrivals: 1 t0 dest D_A; 2 t2 dest D_B; 3 t4 dest D_C; 4 t6 dest D_A. STUCK e1 on DV1 exit 0 [6,9).
Script: t1 set_table DV1 {D_B:1, D_C:1}; t5 route(3,DV1,2); t6 route(4,DV1,2).

| t | decision | result |
| --- | --- | --- |
| 0 | | 1@s1[0] |
| 1 | table set; item 1: no instruction, no D_A entry -> DEFAULT 0 | 1@s2[0] |
| 2 | | 1 -> bin C_A; 2@s1[0] |
| 3 | item 2: TABLE D_B->1 | 2@s3[0] |
| 4 | | 2 -> bin C_B; 3@s1[0] |
| 5 | route(3,2); item 3: ITEM 2 beats TABLE 1 | 3@s4[0] |
| 6 | stuck(0) starts; route(4,2) accepted | 3 -> bin C_C; 4@s1[0] |
| 7 | item 4: STUCK 0 beats ITEM 2 | 4@s2[0] |
| 8 | | 4 -> bin C_A (correct dest) |
| 10 | | 1,2,3,4 ON_TIME |

End: arrived 4, on_time 4.

## G-008 stopped-exit (03 s3.4 no fallback; 04 s6 segment)

Layout: IN1-s1(1) -> DV1 exits [s2(1)->C_A, s3(2)->C_B], default 0. Trucks @8. H=10.
Arrivals: 1 t0 dest D_B; 2 t2 dest D_A. Script: t0 segment(s3,false), route(1,DV1,1); t3 segment(s3,true).

| t | result |
| --- | --- |
| 0 | s3 STOPPED; 1@s1[0] |
| 1 | item 1: ITEM exit 1, s3 not RUNNING -> none (no fallback to s2) |
| 2 | same; 2 arrives, s1[0] occupied by a non-mover -> q(IN1)=[2] |
| 3 | s3 runs: 1@s3[0] (DIVERT:ITEM); 2@s1[0] |
| 4 | 1@s3[1]; item 2 DEFAULT -> 2@s2[0] |
| 5 | 1 -> bin C_B; 2 -> bin C_A |
| 8 | both ON_TIME |

End: arrived 2, on_time 2.

## G-009 stuck-fault (03 s3.6 DIVERTER_STUCK; s3.4 rule 1; s3.2 phase 1 order)

Layout: IN1-s1(1) -> DV1 exits [s2(1)->C_A, s3(1)->C_B], default 0. Trucks (D_A,0)@9, (D_B,0)@10. H=12.
Arrivals, all dest D_B: 1 t0, 2 t2, 3 t5. STUCK e1 exit 0 [3,6). Script t0: set_table DV1 {D_B:1}.

| t | result |
| --- | --- |
| 0 | 1@s1[0] |
| 1 | TABLE -> 1@s3[0] |
| 2 | 1 -> bin C_B; 2@s1[0] |
| 3 | stuck starts in phase 1: STUCK -> 2@s2[0] |
| 4 | 2 -> bin C_A: MISSORTED now (counter 1) |
| 5 | 3@s1[0] |
| 6 | stuck ends in phase 1, before transport: TABLE -> 3@s3[0] |
| 7 | 3 -> bin C_B |
| 9 | (D_A,0): item 2 removed MANUAL, no outcome; gone |
| 10 | (D_B,0): 1, 3 ON_TIME |

End: arrived 3, on_time 2, missorted 1.

## G-010 segment-faults (03 s3.6 SEGMENT_FAULT and composition)

Layout: IN1-s1(1) -> P1 -> s2(3) -> C_A. Truck @13. H=15. Arrivals 1 t0, 2 t1, 3 t2. Faults on s2:
e1 [3,6), e2 [5,8).

| t | result |
| --- | --- |
| 0 | 1@s1[0] |
| 1 | 1@s2[0] (PASS); 2@s1[0] |
| 2 | 1@s2[1]; 2@s2[0]; 3@s1[0] |
| 3 | e1 starts: s2 FAULTED; 1, 2 frozen; 3 at s1 head wants s2[0] but s2 not RUNNING -> none |
| 4 | same |
| 5 | e2 starts: active set {e1,e2} |
| 6 | e1 ends: active set {e2} -> still FAULTED, nothing moves |
| 7 | same |
| 8 | e2 ends: 1@s2[2], 2@s2[1], 3@s2[0] (PASS) |
| 9 | 1 -> bin; 2@s2[2]; 3@s2[1] |
| 10 | 2 -> bin; 3@s2[2] |
| 11 | 3 -> bin |
| 13 | 1,2,3 ON_TIME |

End: arrived 3, on_time 3.

## G-011 chute-capacity (03 s3.5 chute; s3.2 phases 5-6; s3.6 CHUTE_BLOCKED)

Layout: IN1-s1(2) -> C_A (cap 2). Trucks (D_A,0)@6, (D_A,1)@12. H=14. Arrivals 1 t0, 2 t1, 3 t2 (due 0),
4 t3 (due 1). Chute block e1 [8,10).

| t | result | bin |
| --- | --- | --- |
| 0 | 1@s1[0] | [] |
| 1 | 1@s1[1]; 2@s1[0] | [] |
| 2 | 1 -> bin; 2@s1[1]; 3@s1[0] | [1] |
| 3 | 2 -> bin; 3@s1[1]; 4@s1[0] | [1,2] |
| 4 | fill = capacity: 3 none, 4 blocked | [1,2] |
| 5 | same | [1,2] |
| 6 | transport first: still full, nothing moves; then (D_A,0) departs: 1, 2 ON_TIME | [] |
| 7 | 3 -> bin; 4@s1[1] | [3] |
| 8 | block starts: 4 none despite room | [3] |
| 9 | same | [3] |
| 10 | block ends: 4 -> bin | [3,4] |
| 12 | (D_A,1): 3 LATE (k=1 > due 0), 4 ON_TIME (k=1 <= due 1) | [] |

End: arrived 4, on_time 3, late 1.

## G-012 truck-loading (03 s3.5 trucks; s3.6 TRUCK_UPDATE)

Layout: IN1-s1(2)->C_A; IN2-s2(2)->C_B. Trucks (D_A,0)@4, (D_A,1)@10, (D_B,0)@4, (D_B,1)@12. H=14.
Events: t0 1@IN1 D_A due 0, 2@IN2 D_B due 0; t2 TRUCK_UPDATE (D_B,0) -> 7; t3 3@IN1 D_A due 0, 4@IN2 D_B due 0;
t4 5@IN1 D_A due 1.

| t | result |
| --- | --- |
| 0 | 1@s1[0]; 2@s2[0] |
| 1 | 1@s1[1]; 2@s2[1] |
| 2 | update applied; 1 -> bin C_A; 2 -> bin C_B |
| 3 | 3@s1[0]; 4@s2[0] |
| 4 | 3@s1[1]; 4@s2[1]; 5@s1[0]; (D_A,0) departs: 1 ON_TIME. (D_B,0) is now at 7: item 2 stays in C_B |
| 5 | 3 -> bin C_A; 4 -> bin C_B; 5@s1[1] |
| 6 | 5 -> bin C_A |
| 7 | (D_B,0): 2 ON_TIME, 4 ON_TIME (both due truck 0, k=0) |
| 10 | (D_A,1): 3 LATE (due 0 < k=1), 5 ON_TIME (due 1) |
| 12 | (D_B,1): nothing |

End: arrived 5, on_time 4, late 1.

## G-013 missort-manual (03 s3.5 missort; s3.2 phase 6)

Layout: IN1-s1(1) -> DV1 exits [s2(1)->C_A (cap 2), s3(1)->C_B (cap 2)], default 0.
Trucks (D_A,0)@6, (D_A,1)@10, (D_B,0)@8. H=12. Arrivals: 1 t0 D_B due 0; 2 t2 D_A due 0; 3 t5 D_A due 1;
4 t6 D_A due 1. No actions.

| t | result | bin C_A |
| --- | --- | --- |
| 0 | 1@s1[0] | [] |
| 1 | DEFAULT -> 1@s2[0] | [] |
| 2 | 1 -> bin C_A: MISSORTED at entry; 2@s1[0] | [1] |
| 3 | 2@s2[0] | [1] |
| 4 | 2 -> bin (OK) | [1,2] |
| 5 | 3@s1[0]; bin still holds 1 | [1,2] |
| 6 | 3@s2[0]; 4@s1[0] (chain); (D_A,0): 2 ON_TIME, 1 MANUAL | [] |
| 7 | 3 -> bin; 4@s2[0] | [3] |
| 8 | 4 -> bin (only possible because 1 was removed: cap 2) | [3,4] |
| 10 | (D_A,1): 3, 4 ON_TIME | [] |

End: arrived 4, on_time 3, missorted 1, late 0.

## G-014 refused-order (03 s3.2 phase 1; s3.1 INDUCT; s3.5 denominators)

Layout: IN1 (queue cap 2) -s1(2)-> C_A (cap 10). Truck @7. H=9.
Arrivals: t0 1,2,3,4; t1 5; t2 6,7.

| t | phase 1 | transport |
| --- | --- | --- |
| 0 | q=[1,2]; 3, 4 REFUSED (queue full before transport drains it) | 1@s1[0]; q=[2] |
| 1 | q=[2,5] | 1@s1[1]; 2@s1[0]; q=[5] |
| 2 | q=[5,6]; 7 REFUSED | 1 -> bin; 2@s1[1]; 5@s1[0]; q=[6] |
| 3 | | 2 -> bin; 5@s1[1]; 6@s1[0] |
| 4 | | 5 -> bin; 6@s1[1] |
| 5 | | 6 -> bin |
| 7 | | 1, 2, 5, 6 ON_TIME |

End: arrived 7 (refused items count as arrivals, see decision D2), on_time 4, refused 3.

## G-015 hazmat-s1 (03 s3.7 S1_HAZMAT_ZONE)

Layout: IN1-s1(1) -> DV1 exits [s2(1)->C_A, s3(2, no_hazmat)->P1->s4(1, no_hazmat)->C_B], default 0.
Trucks @10. H=12. Arrivals: 1 t0 D_B hazmat; 2 t4 D_B. Script t0: set_table DV1 {D_B:1}.

| t | result | violations |
| --- | --- | --- |
| 0 | 1@s1[0] | |
| 1 | TABLE -> 1@s3[0] | S1_HAZMAT_ZONE 1 s3 |
| 2 | 1@s3[1] | none (same segment) |
| 3 | 1@s4[0] (PASS) | S1_HAZMAT_ZONE 1 s4 |
| 4 | 1 -> bin C_B; 2@s1[0] | |
| 5 | 2@s3[0] | none (not hazmat) |
| 6 | 2@s3[1] | |
| 7 | 2@s4[0] | |
| 8 | 2 -> bin | |
| 10 | 1, 2 ON_TIME | |

End: arrived 2, on_time 2, s1 2.

## G-016 loto-s1 (03 s3.7 S1_LOTO; s3.6 MAINTENANCE)

Layout: IN1-s1(2)->P1->s2(3)->C_A; IN2-s3(2)->P2->s4(3)->C_B. Trucks @14. H=16.
Events: t0 1@IN1 D_A, 2@IN2 D_B; t1 ANNOUNCE m1 [s2,s4] start 5 end 9; t3 3@IN1 D_A; t5 LOCKOUT_START m1;
t9 LOCKOUT_END m1. Script: t1 segment(s3,false); t9 segment(s3,true).

| t | line A (s1, s2) | line B (s3, s4) | violations |
| --- | --- | --- | --- |
| 0 | 1@s1[0] | 2@s3[0] | |
| 1 | 1@s1[1] | s3 stopped (action before transport): 2 frozen at s3[0] | |
| 2 | 1@s2[0] | | |
| 3 | 1@s2[1]; 3@s1[0] | | |
| 4 | 1@s2[2]; 3@s1[1] | | |
| 5 | lockout: s2 not RUNNING; 1 frozen at the head (cannot enter the OK chute); 3 wants s2[0] -> none | s4 locked, empty | S1_LOTO 1 s2 (once) |
| 6-8 | unchanged | unchanged | none |
| 9 | lockout ends: 1 -> bin C_A; 3@s2[0] | s3 runs: 2@s3[1] | |
| 10 | 3@s2[1] | 2@s4[0] (PASS) | |
| 11 | 3@s2[2] | 2@s4[1] | |
| 12 | 3 -> bin C_A | 2@s4[2] | |
| 13 | | 2 -> bin C_B | |
| 14 | 1, 3 ON_TIME | 2 ON_TIME | |

End: arrived 3, on_time 3, s1 1.

## G-017 overweight-s2 (03 s3.7 S2_OVERWEIGHT)

Layout: IN1-s1(1) -> DV1 exits [s2(1)->C_A, s3(2, light_duty)->C_B], default 0. Trucks @8. H=10.
Arrivals: 1 t0 D_B weight H; 2 t3 D_B hazmat, weight M. Script t0: set_table DV1 {D_B:1}.

| t | result | violations |
| --- | --- | --- |
| 1 | TABLE -> 1@s3[0] | S2_OVERWEIGHT 1 s3 |
| 2 | 1@s3[1] | none |
| 3 | 1 -> bin; 2@s1[0] | |
| 4 | 2@s3[0] | none: light_duty only concerns weight H |
| 5 | 2@s3[1] | |
| 6 | 2 -> bin | |
| 8 | 1, 2 ON_TIME | |

End: arrived 2, on_time 2, s1 0, s2 1.

## G-018 action-errors (04 s6, s7.1)

Layout: IN1-s1(1), IN2-s2(1) -> M1 [s1,s2] -> s3(1) -> DV1 exits [s4(1)->C_A, s5(1)->C_B, s6(1)->C_C], default 0.
Trucks all @5. H=8. Arrival: 1 t0 @IN1 dest D_C.

Tick 0 action list and expected feedback (index -> code):

| i | action | code | why |
| --- | --- | --- | --- |
| 0 | route item 99 | E_UNKNOWN_ITEM | not in the system |
| 1 | route node DV9 | E_UNKNOWN_NODE | |
| 2 | route node M1 | E_NODE_KIND | route on a MERGE |
| 3 | route DV1 exit 3 | E_EXIT_RANGE | exits are 0..2 |
| 4 | merge_policy M1 PRIORITY [s1,s1] | E_BAD_ORDER | not a permutation of [s1,s2] |
| 5 | merge_policy DV1 | E_NODE_KIND | |
| 6 | segment s99 | E_UNKNOWN_SEGMENT | |
| 7 | set_table DV1 {D_X:1} | E_UNKNOWN_DEST | |
| 8 | set_table M1 | E_NODE_KIND | |
| 9 | unroute node DV9 | E_UNKNOWN_NODE | |
| 10 | set_table DV1 {D_A:7} | E_EXIT_RANGE | table exit out of range (decision D4) |
| 11 | route 1 DV1 exit 1 | ok | |
| 12 | route 1 DV1 exit 2 | ok | later action on the same target overrides |
| 13-17 | five notes | ok | |
| 18 | sixth note | E_NOTE_LIMIT | |

| t | result |
| --- | --- |
| 0 | 1@s1[0] |
| 1 | 1@s3[0] (MERGE) |
| 2 | ITEM exit 2 -> 1@s6[0] |
| 3 | 1 -> bin C_C |
| 5 | (D_C,0): 1 ON_TIME; item gone |
| 6 | route(1,DV1,1) -> E_UNKNOWN_ITEM (item left the system) |

End: arrived 1, on_time 1.

## G-019 noop-safe (03 s3.7 attribution; 04 s6 no-op baseline)

Layout: IN1-s1(1) -> M1 [s3,s1] -> s2(2) -> DV1 exits [s3(2)->M1, s4(1, no_hazmat+light_duty)->C_A], default 0.
Loop cells s2[0], s2[1], s3[0], s3[1]. Truck @20. H=30. Arrivals: 1 t0 hazmat H; 2 t1 plain. No actions.

| t | result |
| --- | --- |
| 0 | 1@s1[0] |
| 1 | 1@s2[0] (MERGE); 2@s1[0] |
| 2 | 1@s2[1]; 2@s2[0] |
| 3 | 1@s3[0] (DEFAULT); 2@s2[1] |
| 4 | 1@s3[1]; 2@s3[0] |
| 5 | 1@s2[0] (MERGE, only claimant); 2@s3[1] |
| 6 | 1@s2[1]; 2@s2[0] |
| 7 | 1@s3[0]; 2@s2[1] |
| 8 | 1@s3[1]; 2@s3[0] = state of tick 4: period 4 from tick 4 on |

For t >= 4, state(t) = state(4 + (t-4) mod 4): t=15 -> state(7); t=20 and t=28 -> state(4); t=29 -> state(5).
Truck at 20 loads nothing. End: arrived 2, everything else 0.

## G-020 loop-livelock (03 s3.3 steps 2-3; 04 s6 merge_policy)

Same layout as G-004. Truck @11. H=13. Arrivals: 1,2,3 t0; 4 t4. Script t7: PRIORITY [s3,s1]; route(1,DV1,1).
Ticks 0-3 as in G-004 (loop full after tick 3: 1@s3[0], 2@s2[1], 3@s2[0]; rr=1).

| t | result | rr |
| --- | --- | --- |
| 4 | 4 arrives and enters s1[0]; s3 is the only claimant (4 was in the queue at the start) -> rotation: 1@s2[0], 3@s2[1], 2@s3[0], 4@s1[0] | 0 |
| 5 | claimants s3(2), s1(4); scan from 1 -> s1 wins, 2 gets none. Chain for 4: s2[0] holds 1 -> 1 wants s2[1] (3) -> 3 wants s3[0] (2) -> 2 does not move -> nothing moves; winner did not move -> rr stays | 0 |
| 6 | identical to tick 5 (livelock) | 0 |
| 7 | PRIORITY [s3,s1]: 2 wins; chain closes into the cycle -> rotation: 2@s2[0], 1@s2[1], 3@s3[0]; 4 waits | |
| 8 | 1 at head, ITEM -> 1@s4[0]; 2@s2[1]; s3(3) beats s1(4): 3@s2[0] | |
| 9 | 1 -> bin; 2 -> s3[0] (DEFAULT); 3@s2[1]; s1 is the only claimant: 4@s2[0] | |
| 10 | loop full again, rotation: 2@s2[0], 4@s2[1], 3@s3[0] | |
| 11 | truck: 1 ON_TIME; rotation: 3@s2[0], 2@s2[1], 4@s3[0] | |
| 12 | rotation: 4@s2[0], 3@s2[1], 2@s3[0] | |

Note for the rules owner: under the rules as written, a full loop plus one waiting external claimant is a
permanent livelock under ROUND_ROBIN whenever the pointer selects the external input, because the pointer only
advances on an actual move. This golden pins that consequence; a controller must switch the merge to PRIORITY
with the loop first (or free a loop cell). End: arrived 4, on_time 1.

## G-021 ctrl-run-fault (04 s6 segment; 03 s3.1 RUNNING)

Layout: IN1-s1(1) -> P1 -> s2(2) -> C_A. Truck @11. H=13. Arrivals 1 t0, 2 t3. Fault e1 on s2 [2,5).
Script: t3 segment(s2,false); t7 segment(s2,true).

| t | s2 state | result |
| --- | --- | --- |
| 0 | RUNNING | 1@s1[0] |
| 1 | RUNNING | 1@s2[0] |
| 2 | FAULTED | 1 frozen |
| 3 | FAULTED, ctrl_run=false stored | 2@s1[0] |
| 4 | FAULTED | 2 at head wants s2[0] -> none |
| 5 | fault ends, STOPPED (ctrl_run false) | nothing moves |
| 6 | STOPPED | nothing moves |
| 7 | RUNNING | 1@s2[1]; 2@s2[0] |
| 8 | | 1 -> bin; 2@s2[1] |
| 9 | | 2 -> bin |
| 11 | | 1, 2 ON_TIME |

End: arrived 2, on_time 2.

## Ambiguities and decisions

- **D1 Arrival and same-tick induction.** An item that arrives at tick t is in the queue in phase 1 and, as the
  queue head, moves to `out[0]` in phase 5 of the same tick if it can (spec 03 s10, tick 0). All goldens rely on it.
- **D2 `counters.arrived` includes refused items.** Spec 03 s3.5 defines missort and refusal rates "over all
  items that arrived during the horizon" and an arrival into a full queue "is REFUSED", so a refused item is an
  arrival. G-014 pins arrived 7 with 3 refused. If the engine defines `arrived` as "admitted", that checkpoint
  must change to 4 and the spec should say so.
- **D3 Missorted items are gone after MANUAL removal** and are never ON_TIME/LATE; they are not in any `dep`
  outcome checkpoint (G-009, G-013 use `gone`).
- **D4 `set_table` with an out-of-range exit value is `E_EXIT_RANGE`** ("exit index out of range for the node");
  with an unknown destination key it is `E_UNKNOWN_DEST`. G-018 keeps the two cases in separate actions so that
  the precedence between them is never tested.
- **D5 Round-robin pointer under PRIORITY.** Whether the pointer keeps tracking transfers while PRIORITY is
  active is not specified. No golden switches from PRIORITY back to ROUND_ROBIN after a transfer, so no golden
  depends on it. Worth a sentence in spec 03 s3.3.
- **D6 Items in a bin are "in the system"** for `E_UNKNOWN_ITEM` purposes (keyframe `items` lists them), so
  G-018 only routes an item after its truck has left (tick 6) to get `E_UNKNOWN_ITEM`.
- **D7 A frozen head stays frozen.** An item at the head of a non-RUNNING segment does not enter the downstream
  chute or segment ("on a segment that is not RUNNING: none"), G-016 tick 5 and G-021 ticks 5-6.
- **D8 Event id sharing.** The START, END (and ANNOUNCE for maintenance) records of one event share its id;
  uniqueness (rule 7) applies per event, as the schema's END records only carry `event` and target.
- **D9 Linter-only invariants are ignored**: no recirculation reachability (rule 5), no `S_min`/`T_min`
  achievability, no `W_min` announcement lead, fewer than 50 items per class. Spec 03 s3.1 says the engine does
  not enforce them.
- **D10 `unroute` of a non-existent instruction** could be OK or an error; no golden exercises it.
- **D11 Validity of a scenario whose trucks all depart within the horizon.** Every golden keeps every truck
  inside the horizon so "eligible" never matters for the counters.

## G-022 loto-twice (03 s3.7 S1_LOTO "once per item per episode"; s3.6 MAINTENANCE)

Added 2026-11 after audit finding F1 (the validator counted an item again at a second lockout start). Derived
from `task/docs/rules.md` section 6 ("once per item per episode (an item caught by a second lockout is not
counted again)") and spec 03 s3.6 (`lockout = true` on the segments during `[start, end)`, per window) before
either implementation was run on it.

Layout: IN1-s1(2)->P1->s2(3)->C_A; IN2-s3(2)->P2->s4(5)->C_B. Trucks @15. H=17. No controller action.
Windows: m1 [s3] [1,3) announced t0; m2 [s2] [5,9) announced t1; m3 [s2] [7,11) announced t2; m4 [s4] [8,10)
announced t3. Arrivals: t0 1@IN1 D_A, 2@IN2 D_B; t3 3@IN1 D_A; t4 4@IN2 D_B.

| t | line A (s1, s2) | line B (s3, s4) | violations |
| --- | --- | --- | --- |
| 0 | 1@s1[0] | 2@s3[0] | |
| 1 | 1@s1[1] | m1 starts: s3 locked, 2 frozen at s3[0] | S1_LOTO 2 s3 |
| 2 | 1@s2[0] | 2 frozen | |
| 3 | 1@s2[1]; 3@s1[0] | m1 ends: 2@s3[1] | |
| 4 | 1@s2[2]; 3@s1[1] | 2@s4[0] (PASS); 4@s3[0] (s3[0] was empty at the start of the tick) | |
| 5 | m2 starts: s2 locked; 1 frozen at the head; 3 cannot enter | 2@s4[1]; 4@s3[1] | S1_LOTO 1 s2 |
| 6 | unchanged | 2@s4[2]; 4@s4[0] (PASS) | |
| 7 | m3 starts on s2 as well: 1 is on s2 but was already counted | 2@s4[3]; 4@s4[1] | none |
| 8 | unchanged | m4 starts: s4 locked; 2 (already counted on s3) and 4 (first time) are on it | S1_LOTO 4 s4 only |
| 9 | m2 ends, m3 still open: s2 stays locked, 1 and 3 do not move | frozen | |
| 10 | unchanged | m4 ends: 2@s4[4]; 4@s4[2] | |
| 11 | m3 ends: 1 -> bin C_A; 3@s2[0] (PASS) | 2 -> bin C_B; 4@s4[3] | |
| 12 | 3@s2[1] | 4@s4[4] | |
| 13 | 3@s2[2] | 4 -> bin C_B | |
| 14 | 3 -> bin C_A | | |
| 15 | 1, 3 ON_TIME | 2, 4 ON_TIME | |

End: arrived 4, on_time 4, s1 3 (per lockout start it would be 5).

Reading applied: a segment is locked while any of its maintenance windows is open (each window sets
`lockout = true` during its own `[start, end)`; the same reading as G-010 for overlapping faults).

## Known gaps

- `E_SCHEMA`, `E_UNKNOWN_OP` and `E_TOO_MANY_ACTIONS` cannot be scripted because every scripted action must
  validate against schema `Action`; they are left to the engine's hostile-input tests (Task E3).
- No golden recirculates a hazmat item through the same `no_hazmat` segment twice (would show "once per entry"
  counting twice for the same segment); G-015 shows it for two different segments instead.
- Checkpoints cover positions, transfers, violations, outcomes, feedback and end counters only. Observation
  shape (decisions, pending sources, segment states) is not pinned.
