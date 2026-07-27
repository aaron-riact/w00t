(deftemplate phase (slot name))
(deftemplate arm (slot position) (slot state) (slot fork) (slot g1) (slot g2))
(deftemplate station (slot vise) (slot part))
(deftemplate cnc (slot bay1) (slot bay2))
(deftemplate vise (slot id) (slot part))
(deftemplate part (slot id) (slot state))
(deftemplate source (slot count))
(deftemplate output (slot count))
(deftemplate do (slot action) (slot arg1) (slot arg2))

; --- Phase advances (no (not (do)) guard — fire freely when done) ---
(defrule adv-FV  ?p<-(phase (name FETCH_VISE))    (station (vise vA))                              => (retract ?p) (assert (phase (name LOAD_RAW))))
(defrule adv-LR  ?p<-(phase (name LOAD_RAW))      (station (vise vA) (part ?x&:(neq ?x nil)))      => (retract ?p) (assert (phase (name SHUTTLE))))
(defrule adv-SH  ?p<-(phase (name SHUTTLE))       (cnc (bay1 vA))                                  => (retract ?p) (assert (phase (name PROCESS))))
(defrule adv-PR  ?p<-(phase (name PROCESS))       (cnc (bay1 vA)) (vise (id vA) (part ?x)) (test (neq ?x nil)) (not (part (id ?x) (state RAW)))  => (retract ?p) (assert (phase (name RETURN))))
(defrule adv-RT  ?p<-(phase (name RETURN))        (station (vise vA))                              => (retract ?p) (assert (phase (name EXTRACT))))
(defrule adv-EX  ?p<-(phase (name EXTRACT))       (arm (g1 ?g&:(neq ?g nil))) (station (vise vA) (part nil))  => (retract ?p) (assert (phase (name FREE_STATION))))
(defrule adv-FS  ?p<-(phase (name FREE_STATION))  (cnc (bay1 vA))                                  => (retract ?p) (assert (phase (name FETCH_VB))))
(defrule adv-FB  ?p<-(phase (name FETCH_VB))      (station (vise vB))                              => (retract ?p) (assert (phase (name PLACE_SEMI))))
(defrule adv-PS  ?p<-(phase (name PLACE_SEMI))    (station (vise vB) (part ?x&:(neq ?x nil)))      => (retract ?p) (assert (phase (name SHUTTLE_VB))))
(defrule adv-SB  ?p<-(phase (name SHUTTLE_VB))    (cnc (bay2 vB))                                  => (retract ?p) (assert (phase (name PROCESS_VB))))
(defrule adv-PB  ?p<-(phase (name PROCESS_VB))    (cnc (bay2 vB)) (vise (id vB) (part ?x)) (test (neq ?x nil)) (not (part (id ?x) (state SEMI))) => (retract ?p) (assert (phase (name RETURN_VB))))
(defrule adv-RB  ?p<-(phase (name RETURN_VB))     (station (vise vB))                              => (retract ?p) (assert (phase (name EXTRACT_DONE))))
(defrule adv-ED  ?p<-(phase (name EXTRACT_DONE))  (arm (g1 ?g&:(neq ?g nil))) (station (vise vB) (part nil))  => (retract ?p) (assert (phase (name OUTPUT))))
(defrule adv-OU  ?p<-(phase (name OUTPUT))        (arm (g1 nil) (g2 nil)) (source (count ?sn))     => (retract ?p) (if (> ?sn 0) then (assert (phase (name CLEAR_STATION))) else (assert (phase (name DONE)))))
(defrule adv-CS  ?p<-(phase (name CLEAR_STATION)) (cnc (bay2 vB))                                  => (retract ?p) (assert (phase (name FETCH_VISE))))

; --- Action rules ---

; FETCH: bring vise from CNC to station
(defrule act-FV
    (phase (name FETCH_VISE))
    (arm (state IDLE) (position ?p) (fork ?f))
    (not (station (vise vA)))
    (not (do))
    =>
    (if (eq ?p CNC) then
        (if (eq ?f nil) then (assert (do (action pick_vise) (arg1 vA)))
        else (assert (do (action move_to) (arg1 STATION))))
    else (if (and (eq ?p STATION) (neq ?f nil)) then (assert (do (action place_vise)))
    else (assert (do (action move_to) (arg1 CNC))))))

; RETURN: bring vise from CNC to station (same pattern as FETCH)
(defrule act-RT
    (phase (name RETURN))
    (arm (state IDLE) (position ?p) (fork ?f))
    (not (station (vise vA)))
    (not (do))
    =>
    (if (eq ?p CNC) then
        (if (eq ?f nil) then (assert (do (action pick_vise) (arg1 vA)))
        else (assert (do (action move_to) (arg1 STATION))))
    else (if (and (eq ?p STATION) (neq ?f nil)) then (assert (do (action place_vise)))
    else (assert (do (action move_to) (arg1 CNC))))))

; FETCH_VB: bring vB from CNC to station
(defrule act-FB
    (phase (name FETCH_VB))
    (arm (state IDLE) (position ?p) (fork ?f) (g1 ?g1&:(neq ?g1 nil)))
    (not (station (vise vB)))
    (not (do))
    =>
    (if (eq ?p CNC) then
        (if (eq ?f nil) then (assert (do (action pick_vise) (arg1 vB)))
        else (assert (do (action move_to) (arg1 STATION))))
    else (if (and (eq ?p STATION) (neq ?f nil)) then (assert (do (action place_vise)))
    else (assert (do (action move_to) (arg1 CNC))))))

; RETURN_VB: bring vB from CNC to station
(defrule act-RB
    (phase (name RETURN_VB))
    (arm (state IDLE) (position ?p) (fork ?f))
    (not (station (vise vB)))
    (not (do))
    =>
    (if (eq ?p CNC) then
        (if (eq ?f nil) then (assert (do (action pick_vise) (arg1 vB)))
        else (assert (do (action move_to) (arg1 STATION))))
    else (if (and (eq ?p STATION) (neq ?f nil)) then (assert (do (action place_vise)))
    else (assert (do (action move_to) (arg1 CNC))))))

; SHUTTLE: move vise (with part) from station to CNC bay
(defrule act-SH
    (phase (name SHUTTLE))
    (arm (state IDLE) (position ?p) (fork ?f))
    (not (cnc (bay1 vA)))
    (not (do))
    =>
    (if (and (eq ?p STATION) (eq ?f nil)) then (assert (do (action pick_vise)))
    else (if (eq ?f nil) then (assert (do (action move_to) (arg1 STATION)))
    else (if (eq ?p CNC) then (assert (do (action place_vise)))
    else (assert (do (action move_to) (arg1 CNC)))))))

; FREE_STATION: return empty vise from station to CNC bay
(defrule act-FS
    (phase (name FREE_STATION))
    (arm (state IDLE) (position ?p) (fork ?f))
    (not (cnc (bay1 vA)))
    (not (do))
    =>
    (if (and (eq ?p STATION) (eq ?f nil)) then (assert (do (action pick_vise)))
    else (if (eq ?f nil) then (assert (do (action move_to) (arg1 STATION)))
    else (if (eq ?p CNC) then (assert (do (action place_vise)))
    else (assert (do (action move_to) (arg1 CNC)))))))

; SHUTTLE_VB: move vB (with part) from station to CNC bay2
(defrule act-SB
    (phase (name SHUTTLE_VB))
    (arm (state IDLE) (position ?p) (fork ?f))
    (not (cnc (bay2 vB)))
    (not (do))
    =>
    (if (and (eq ?p STATION) (eq ?f nil)) then (assert (do (action pick_vise)))
    else (if (eq ?f nil) then (assert (do (action move_to) (arg1 STATION)))
    else (if (eq ?p CNC) then (assert (do (action place_vise)))
    else (assert (do (action move_to) (arg1 CNC)))))))

; CLEAR_STATION: return empty vise from station to its CNC bay (multi-part)
(defrule act-CS
    (phase (name CLEAR_STATION))
    (arm (state IDLE) (position ?p) (fork ?f))
    (not (cnc (bay2 vB)))
    (not (do))
    =>
    (if (and (eq ?p STATION) (eq ?f nil)) then (assert (do (action pick_vise)))
    else (if (eq ?f nil) then (assert (do (action move_to) (arg1 STATION)))
    else (if (eq ?p CNC) then (assert (do (action place_vise)))
    else (assert (do (action move_to) (arg1 CNC)))))))

; LOAD_RAW: pick raw part from source, place in vA at station
(defrule act-LR
    (phase (name LOAD_RAW))
    (arm (state IDLE) (position ?p) (fork nil) (g1 ?g1))
    (not (station (vise vA) (part ?x&:(neq ?x nil))))
    (not (do))
    =>
    (if (eq ?p SOURCE) then
        (if (eq ?g1 nil) then (assert (do (action pick_source) (arg1 ONE)))
        else (assert (do (action move_to) (arg1 STATION))))
    else (if (eq ?p STATION) then
        (if (neq ?g1 nil) then (assert (do (action place_part) (arg1 ONE)))
        else (assert (do (action move_to) (arg1 SOURCE))))
    else (if (eq ?g1 nil) then (assert (do (action move_to) (arg1 SOURCE)))
    else (assert (do (action move_to) (arg1 STATION)))))))

; EXTRACT: take part from vA at station into gripper
(defrule act-EX
    (phase (name EXTRACT))
    (arm (state IDLE) (position ?p) (fork nil) (g1 ?g1))
    (station (vise vA) (part ?x&:(neq ?x nil)))
    (test (eq ?g1 nil))
    (not (do))
    =>
    (if (eq ?p STATION) then (assert (do (action pick_part) (arg1 ONE)))
    else (assert (do (action move_to) (arg1 STATION)))))

; EXTRACT_DONE: take done part from vB at station into gripper
(defrule act-ED
    (phase (name EXTRACT_DONE))
    (arm (state IDLE) (position ?p) (fork nil) (g1 ?g1))
    (station (vise vB) (part ?x&:(neq ?x nil)))
    (test (eq ?g1 nil))
    (not (do))
    =>
    (if (eq ?p STATION) then (assert (do (action pick_part) (arg1 ONE)))
    else (assert (do (action move_to) (arg1 STATION)))))

; PLACE_SEMI: put part from gripper into vB at station
(defrule act-PS
    (phase (name PLACE_SEMI))
    (arm (state IDLE) (position ?p) (fork nil) (g1 ?g1&:(neq ?g1 nil)))
    (not (station (vise vB) (part ?x&:(neq ?x nil))))
    (not (do))
    =>
    (if (eq ?p STATION) then (assert (do (action place_part) (arg1 ONE)))
    else (assert (do (action move_to) (arg1 STATION)))))

; PROCESS: run CNC
(defrule act-PR
    (phase (name PROCESS))
    (arm (state IDLE))
    (cnc (bay1 ?b1&:(neq ?b1 nil)) (bay2 ?b2&:(neq ?b2 nil)))
    (vise (id vA) (part ?x&:(neq ?x nil)))
    (part (id ?x) (state RAW))
    (not (do))
    =>
    (assert (do (action process))))
(defrule act-PB
    (phase (name PROCESS_VB))
    (arm (state IDLE))
    (cnc (bay1 ?b1&:(neq ?b1 nil)) (bay2 ?b2&:(neq ?b2 nil)))
    (vise (id vB) (part ?x&:(neq ?x nil)))
    (part (id ?x) (state SEMI))
    (not (do))
    =>
    (assert (do (action process))))

; OUTPUT: move done part to output
(defrule act-OU
    (phase (name OUTPUT))
    (arm (state IDLE) (position ?p) (fork nil) (g1 ?g1&:(neq ?g1 nil)))
    (not (arm (g1 nil) (g2 nil)))
    (not (do))
    =>
    (if (eq ?p OUTPUT) then (assert (do (action place_output) (arg1 ONE)))
    else (assert (do (action move_to) (arg1 OUTPUT)))))
