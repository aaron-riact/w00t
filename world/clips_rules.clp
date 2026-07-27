; === World state templates ===
(deftemplate arm
    (slot position (type SYMBOL))
    (slot state (type SYMBOL))
    (slot fork (type SYMBOL))
    (slot g1 (type SYMBOL))
    (slot g2 (type SYMBOL)))

(deftemplate station
    (slot vise (type SYMBOL))
    (slot part (type SYMBOL)))

(deftemplate cnc
    (slot bay1 (type SYMBOL))
    (slot bay2 (type SYMBOL)))

(deftemplate vise
    (slot id (type SYMBOL))
    (slot part (type SYMBOL)))

(deftemplate part
    (slot id (type SYMBOL))
    (slot state (type SYMBOL)))

(deftemplate source
    (slot count (type INTEGER)))

(deftemplate output
    (slot count (type INTEGER)))

(deftemplate do
    (slot action (type SYMBOL))
    (slot arg1 (type SYMBOL))
    (slot arg2 (type SYMBOL)))

(deftemplate goal
    (slot task (type SYMBOL))
    (slot vise (type SYMBOL))
    (slot part (type SYMBOL)))


; ======================================================================
; DECISION rules — fire only when no goal exists.
; ======================================================================

(defrule decide-output
    (declare (salience 70))
    (not (goal))
    (arm (g1 ?g1&:(neq ?g1 nil)) (g2 ?g2))
    (part (id ?g1) (state DONE))
    =>
    (assert (goal (task OUTPUT) (vise nil) (part ?g1))))

(defrule decide-extract-semi-from-vA
    (declare (salience 60))
    (not (goal))
    (station (vise vA) (part ?p&:(neq ?p nil)))
    (arm (g1 nil))
    (part (id ?p) (state SEMI))
    =>
    (assert (goal (task EXTRACT) (vise vA) (part ?p))))

(defrule decide-extract-done
    (declare (salience 60))
    (not (goal))
    (station (vise ?v&:(neq ?v nil)) (part ?p&:(neq ?p nil)))
    (arm (g1 nil))
    (part (id ?p) (state DONE))
    =>
    (assert (goal (task EXTRACT) (vise ?v) (part ?p))))

(defrule decide-place-semi-g1
    (declare (salience 55))
    (not (goal))
    (station (vise vB) (part nil))
    (arm (g1 ?g1&:(neq ?g1 nil)) (g2 ?g2))
    (part (id ?g1) (state SEMI))
    =>
    (assert (goal (task PLACE_SEMI) (vise vB) (part ?g1))))

(defrule decide-place-semi-g2
    (declare (salience 55))
    (not (goal))
    (station (vise vB) (part nil))
    (arm (g1 ?g1) (g2 ?g2&:(neq ?g2 nil)))
    (part (id ?g2) (state SEMI))
    =>
    (assert (goal (task PLACE_SEMI) (vise vB) (part ?g2))))

(defrule decide-process-bay1
    (declare (salience 50))
    (not (goal))
    (cnc (bay1 ?b1&:(neq ?b1 nil)) (bay2 ?b2&:(neq ?b2 nil)))
    (vise (id ?b1) (part ?vp1&:(neq ?vp1 nil)))
    (part (id ?vp1) (state RAW))
    =>
    (assert (goal (task PROCESS) (vise nil) (part nil))))

(defrule decide-process-bay2
    (declare (salience 50))
    (not (goal))
    (cnc (bay1 ?b1&:(neq ?b1 nil)) (bay2 ?b2&:(neq ?b2 nil)))
    (vise (id ?b2) (part ?vp2&:(neq ?vp2 nil)))
    (part (id ?vp2) (state SEMI))
    =>
    (assert (goal (task PROCESS) (vise nil) (part nil))))

(defrule decide-return-bay1
    (declare (salience 40))
    (not (goal))
    (station (vise nil))
    (cnc (bay1 ?b1&:(neq ?b1 nil)))
    (vise (id ?b1) (part ?vp1&:(neq ?vp1 nil)))
    (part (id ?vp1) (state SEMI | DONE))
    =>
    (assert (goal (task RETURN) (vise ?b1) (part nil))))

(defrule decide-return-bay2
    (declare (salience 40))
    (not (goal))
    (station (vise nil))
    (cnc (bay2 ?b2&:(neq ?b2 nil)))
    (vise (id ?b2) (part ?vp2&:(neq ?vp2 nil)))
    (part (id ?vp2) (state SEMI | DONE))
    =>
    (assert (goal (task RETURN) (vise ?b2) (part nil))))

(defrule decide-shuttle
    (declare (salience 30))
    (not (goal))
    (station (vise ?v&:(neq ?v nil)) (part ?p&:(neq ?p nil)))
    (cnc (bay1 ?b1) (bay2 ?b2))
    (test (or (and (eq ?v vA) (eq ?b1 nil))
              (and (eq ?v vB) (eq ?b2 nil))))
    =>
    (assert (goal (task SHUTTLE) (vise ?v) (part ?p))))

(defrule decide-load-raw
    (declare (salience 20))
    (not (goal))
    (station (vise vA) (part nil))
    (source (count ?sc&:(> ?sc 0)))
    =>
    (assert (goal (task LOAD_RAW) (vise nil) (part nil))))

(defrule decide-fetch-vb
    (declare (salience 15))
    (not (goal))
    (station (vise nil))
    (arm (g1 ?g1&:(neq ?g1 nil)))
    (part (id ?g1) (state SEMI))
    (cnc (bay2 ?b2&:(neq ?b2 nil)))
    =>
    (assert (goal (task FETCH_VB) (vise nil) (part ?g1))))

(defrule decide-fetch-vise
    (declare (salience 10))
    (not (goal))
    (station (vise nil))
    (cnc (bay1 ?b1) (bay2 ?b2))
    (test (or (neq ?b1 nil) (neq ?b2 nil)))
    =>
    (assert (goal (task FETCH_VISE) (vise nil) (part nil))))

(defrule decide-free-station
    (declare (salience 5))
    (not (goal))
    (station (vise ?v&:(neq ?v nil)) (part nil))
    (cnc (bay1 ?b1) (bay2 ?b2))
    (test (or (and (eq ?v vA) (eq ?b1 nil))
              (and (eq ?v vB) (eq ?b2 nil))))
    =>
    (assert (goal (task FREE_STATION) (vise ?v) (part nil))))


; ======================================================================
; EXECUTION rules for FETCH_VISE
; ======================================================================
(defrule fetch-move-to-cnc
    (goal (task FETCH_VISE))
    (arm (state IDLE) (position ?pos&:(neq ?pos CNC))
         (fork nil))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 CNC))))

(defrule fetch-pick
    (goal (task FETCH_VISE))
    (arm (state IDLE) (position CNC) (fork nil))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action pick_vise))))

(defrule fetch-move-to-station
    (goal (task FETCH_VISE))
    (arm (state IDLE) (position ?pos&:(neq ?pos STATION))
         (fork ?f&:(neq ?f nil)))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 STATION))))

(defrule fetch-place
    (goal (task FETCH_VISE))
    (arm (state IDLE) (position STATION)
         (fork ?f&:(neq ?f nil)))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action place_vise))))

(defrule fetch-done
    (declare (salience 5))
    ?goal <- (goal (task FETCH_VISE))
    (station (vise ?v&:(neq ?v nil)))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for FETCH_VB
; ======================================================================
(defrule fetch-vb-move-to-cnc
    (goal (task FETCH_VB))
    (arm (state IDLE) (position ?pos&:(neq ?pos CNC))
         (fork nil) (g1 ?g1&:(neq ?g1 nil)) (g2 ?g2))
    (part (id ?g1) (state SEMI))
    (cnc (bay2 ?b2&:(neq ?b2 nil)))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 CNC))))

(defrule fetch-vb-pick
    (goal (task FETCH_VB))
    (arm (state IDLE) (position CNC) (fork nil))
    (cnc (bay2 ?b2&:(neq ?b2 nil)))
    (not (do))
    =>
    (assert (do (action pick_vise) (arg1 vB))))

(defrule fetch-vb-move-to-station
    (goal (task FETCH_VB))
    (arm (state IDLE) (position ?pos&:(neq ?pos STATION))
         (fork ?f&:(neq ?f nil)) (g1 ?g1&:(neq ?g1 nil)) (g2 ?g2))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 STATION))))

(defrule fetch-vb-place
    (goal (task FETCH_VB))
    (arm (state IDLE) (position STATION)
         (fork ?f&:(neq ?f nil)) (g1 ?g1) (g2 ?g2))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action place_vise))))

(defrule fetch-vb-done
    (declare (salience 5))
    ?goal <- (goal (task FETCH_VB))
    (station (vise vB))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for FREE_STATION
; ======================================================================
(defrule free-pick
    (goal (task FREE_STATION))
    (arm (state IDLE) (position STATION) (fork nil))
    (station (vise ?v&:(neq ?v nil)) (part nil))
    (not (do))
    =>
    (assert (do (action pick_vise))))

(defrule free-move-to-cnc
    (goal (task FREE_STATION))
    (arm (state IDLE) (position ?pos&:(neq ?pos CNC))
         (fork ?f&:(neq ?f nil)))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 CNC))))

(defrule free-place
    (goal (task FREE_STATION))
    (arm (state IDLE) (position CNC)
         (fork ?f&:(neq ?f nil)))
    (not (do))
    =>
    (assert (do (action place_vise))))

(defrule free-done
    (declare (salience 5))
    ?goal <- (goal (task FREE_STATION) (vise ?v))
    (cnc (bay1 ?b1) (bay2 ?b2))
    (test (or (and (eq ?v vA) (eq ?b1 vA))
              (and (eq ?v vB) (eq ?b2 vB))))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for LOAD_RAW
; ======================================================================
(defrule load-move-to-source
    (goal (task LOAD_RAW))
    (arm (state IDLE) (position ?pos&:(neq ?pos SOURCE))
         (fork nil) (g1 nil) (g2 nil))
    (station (vise vA) (part nil))
    (source (count ?sc&:(> ?sc 0)))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 SOURCE))))

(defrule load-pick
    (goal (task LOAD_RAW))
    (arm (state IDLE) (position SOURCE)
         (fork nil) (g1 nil))
    (station (vise vA) (part nil))
    (source (count ?sc&:(> ?sc 0)))
    (not (do))
    =>
    (assert (do (action pick_source) (arg1 ONE))))

(defrule load-move-to-station
    (goal (task LOAD_RAW))
    (arm (state IDLE) (position ?pos&:(neq ?pos STATION))
         (fork nil) (g1 ?g1&:(neq ?g1 nil)))
    (station (vise vA) (part nil))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 STATION))))

(defrule load-place
    (goal (task LOAD_RAW))
    (arm (state IDLE) (position STATION)
         (fork nil) (g1 ?g1&:(neq ?g1 nil)))
    (station (vise vA) (part nil))
    (not (do))
    =>
    (assert (do (action place_part) (arg1 ONE))))

(defrule load-done
    (declare (salience 5))
    ?goal <- (goal (task LOAD_RAW))
    (station (vise vA) (part ?p&:(neq ?p nil)))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for SHUTTLE
; ======================================================================
(defrule shuttle-pick
    (goal (task SHUTTLE) (vise ?v) (part ?p))
    (arm (state IDLE) (position STATION) (fork nil))
    (station (vise ?v) (part ?p))
    (not (do))
    =>
    (assert (do (action pick_vise))))

(defrule shuttle-move-to-cnc
    (goal (task SHUTTLE))
    (arm (state IDLE) (position ?pos&:(neq ?pos CNC))
         (fork ?f&:(neq ?f nil)))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 CNC))))

(defrule shuttle-place
    (goal (task SHUTTLE))
    (arm (state IDLE) (position CNC)
         (fork ?f&:(neq ?f nil)))
    (not (do))
    =>
    (assert (do (action place_vise))))

(defrule shuttle-done
    (declare (salience 5))
    ?goal <- (goal (task SHUTTLE) (vise ?v) (part ?p))
    (cnc (bay1 ?b1) (bay2 ?b2))
    (test (or (and (eq ?v vA) (eq ?b1 vA))
              (and (eq ?v vB) (eq ?b2 vB))))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for PROCESS
; ======================================================================
(defrule process-run
    (goal (task PROCESS))
    (cnc (bay1 ?b1&:(neq ?b1 nil)) (bay2 ?b2&:(neq ?b2 nil)))
    (arm (state IDLE) (position ?pos))
    (not (do))
    =>
    (assert (do (action process))))

(defrule process-done
    (declare (salience 5))
    ?goal <- (goal (task PROCESS))
    (cnc (bay1 ?b1&:(neq ?b1 nil)) (bay2 ?b2&:(neq ?b2 nil)))
    (not (or (and (vise (id ?b1) (part ?vp1&:(neq ?vp1 nil)))
                  (part (id ?vp1) (state RAW)))
             (and (vise (id ?b2) (part ?vp2&:(neq ?vp2 nil)))
                  (part (id ?vp2) (state SEMI)))))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for RETURN
; ======================================================================
(defrule return-move-to-cnc
    (goal (task RETURN) (vise ?v))
    (arm (state IDLE) (position ?pos&:(neq ?pos CNC))
         (fork nil))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 CNC))))

(defrule return-pick
    (goal (task RETURN) (vise ?v))
    (arm (state IDLE) (position CNC) (fork nil))
    (cnc (bay1 ?b1) (bay2 ?b2))
    (test (or (and (eq ?v vA) (eq ?b1 vA))
              (and (eq ?v vB) (eq ?b2 vB))))
    (not (do))
    =>
    (assert (do (action pick_vise) (arg1 ?v))))

(defrule return-move-to-station
    (goal (task RETURN))
    (arm (state IDLE) (position ?pos&:(neq ?pos STATION))
         (fork ?f&:(neq ?f nil)))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 STATION))))

(defrule return-place
    (goal (task RETURN))
    (arm (state IDLE) (position STATION)
         (fork ?f&:(neq ?f nil)))
    (station (vise nil))
    (not (do))
    =>
    (assert (do (action place_vise))))

(defrule return-done
    (declare (salience 5))
    ?goal <- (goal (task RETURN) (vise ?v))
    (station (vise ?v))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for EXTRACT
; ======================================================================
(defrule extract-move-to-station
    (goal (task EXTRACT))
    (arm (state IDLE) (position ?pos&:(neq ?pos STATION))
         (fork nil))
    (station (vise ?v&:(neq ?v nil)) (part ?p&:(neq ?p nil)))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 STATION))))

(defrule extract-pick
    (goal (task EXTRACT))
    (arm (state IDLE) (position STATION) (fork nil)
         (g1 nil) (g2 ?g2))
    (station (vise ?v&:(neq ?v nil)) (part ?p&:(neq ?p nil)))
    (not (do))
    =>
    (assert (do (action pick_part) (arg1 ONE))))

(defrule extract-done
    (declare (salience 5))
    ?goal <- (goal (task EXTRACT))
    (arm (g1 ?g1&:(neq ?g1 nil)))
    (station (vise ?v) (part nil))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for PLACE_SEMI
; ======================================================================
(defrule place-semi-move-to-station
    (goal (task PLACE_SEMI))
    (arm (state IDLE) (position ?pos&:(neq ?pos STATION))
         (fork nil))
    (station (vise vB) (part nil))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 STATION))))

(defrule place-semi-do-g1
    (goal (task PLACE_SEMI) (part ?p))
    (arm (state IDLE) (position STATION) (fork nil)
         (g1 ?p&:(neq ?p nil)) (g2 ?g2))
    (station (vise vB) (part nil))
    (not (do))
    =>
    (assert (do (action place_part) (arg1 ONE))))

(defrule place-semi-do-g2
    (goal (task PLACE_SEMI) (part ?p))
    (arm (state IDLE) (position STATION) (fork nil)
         (g1 ?g1) (g2 ?p&:(neq ?p nil)))
    (station (vise vB) (part nil))
    (not (do))
    =>
    (assert (do (action place_part) (arg1 TWO))))

(defrule place-semi-done
    (declare (salience 5))
    ?goal <- (goal (task PLACE_SEMI))
    (station (vise vB) (part ?p&:(neq ?p nil)))
    =>
    (retract ?goal))


; ======================================================================
; EXECUTION rules for OUTPUT
; ======================================================================
(defrule output-move
    (goal (task OUTPUT))
    (arm (state IDLE) (position ?pos&:(neq ?pos OUTPUT))
         (fork nil) (g1 ?g1&:(neq ?g1 nil)))
    (part (id ?g1) (state DONE))
    (not (do))
    =>
    (assert (do (action move_to) (arg1 OUTPUT))))

(defrule output-place
    (goal (task OUTPUT))
    (arm (state IDLE) (position OUTPUT)
         (fork nil) (g1 ?g1&:(neq ?g1 nil)))
    (part (id ?g1) (state DONE))
    (not (do))
    =>
    (assert (do (action place_output) (arg1 ONE))))

(defrule output-done
    (declare (salience 5))
    ?goal <- (goal (task OUTPUT))
    (arm (g1 nil) (g2 nil))
    (output (count ?oc))
    =>
    (retract ?goal))
