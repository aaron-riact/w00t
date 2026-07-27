(deftemplate arm (slot state) (slot g1) (slot g2))
(deftemplate station (slot vise) (slot part))
(deftemplate cnc (slot bay1) (slot bay2))
(deftemplate vise (slot id) (slot part))
(deftemplate part (slot id) (slot state))
(deftemplate source (slot count))
(deftemplate output (slot count))
(deftemplate do (slot action) (slot arg1))

(defrule fetch-vA-source
    (declare (salience 5))
    (arm (state IDLE) (g1 ?g1) (g2 ?g2))
    (test (or (eq ?g1 nil) (eq ?g2 nil)))
    (station (vise nil))
    (cnc (bay1 vA) (bay2 ?))
    (vise (id vA) (part nil))
    (vise (id vB) (part nil))
    (source (count ?n&:(> ?n 0)))
    (not (do))
    =>
    (assert (do (action fetch_vise) (arg1 vA))))

(defrule fetch-vA-processed
    (arm (state IDLE) (g1 ?) (g2 ?))
    (station (vise nil))
    (cnc (bay1 vA) (bay2 ?))
    (vise (id vA) (part ?vp&:(neq ?vp nil)))
    (part (id ?vp) (state SEMI))
    (not (do))
    =>
    (assert (do (action fetch_vise) (arg1 vA))))

(defrule fetch-vB-semi-g1
    (arm (state IDLE) (g1 ?g&:(neq ?g nil)) (g2 ?))
    (station (vise nil))
    (part (id ?g) (state SEMI))
    (not (do))
    =>
    (assert (do (action fetch_vise) (arg1 vB))))

(defrule fetch-vB-semi-g2
    (arm (state IDLE) (g1 ?) (g2 ?g&:(neq ?g nil)))
    (station (vise nil))
    (part (id ?g) (state SEMI))
    (not (do))
    =>
    (assert (do (action fetch_vise) (arg1 vB))))

(defrule fetch-vB-processed
    (arm (state IDLE) (g1 ?g1) (g2 ?g2))
    (station (vise nil))
    (cnc (bay2 vB) (bay1 ?))
    (vise (id vB) (part ?vp&:(neq ?vp nil)))
    (part (id ?vp) (state DONE))
    (vise (id vA) (part ?vap))
    (test (or (eq ?vap nil) (neq ?g1 nil) (neq ?g2 nil)))
    (not (do))
    =>
    (assert (do (action fetch_vise) (arg1 vB))))

(defrule load-raw
    (arm (state IDLE) (g1 ?g1) (g2 ?g2))
    (test (or (eq ?g1 nil) (eq ?g2 nil)))
    (station (vise vA) (part nil))
    (source (count ?n&:(> ?n 0)))
    (not (do))
    =>
    (assert (do (action load_raw))))

(defrule shuttle
    (arm (state IDLE) (g1 ?) (g2 ?))
    (station (vise ?v) (part ?p&:(neq ?p nil)))
    (not (do))
    =>
    (assert (do (action shuttle))))

(defrule process-raw
    (declare (salience 10))
    (arm (state IDLE) (g1 nil) (g2 nil))
    (cnc (bay1 ?b1&:(neq ?b1 nil)) (bay2 ?b2&:(neq ?b2 nil)))
    (vise (id ?b1) (part ?p1&:(neq ?p1 nil)))
    (part (id ?p1) (state RAW))
    (not (do))
    =>
    (assert (do (action process))))

(defrule process-semi
    (declare (salience 10))
    (arm (state IDLE) (g1 nil) (g2 nil))
    (cnc (bay1 ?b1&:(neq ?b1 nil)) (bay2 ?b2&:(neq ?b2 nil)))
    (vise (id ?b2) (part ?p2&:(neq ?p2 nil)))
    (part (id ?p2) (state SEMI))
    (not (do))
    =>
    (assert (do (action process))))

(defrule extract-vA
    (arm (state IDLE) (g1 ?g1) (g2 ?g2))
    (test (or (eq ?g1 nil) (eq ?g2 nil)))
    (station (vise vA) (part ?p&:(neq ?p nil)))
    (part (id ?p) (state SEMI))
    (not (do))
    =>
    (assert (do (action extract))))

(defrule extract-vB
    (arm (state IDLE) (g1 ?g1) (g2 ?g2))
    (test (or (eq ?g1 nil) (eq ?g2 nil)))
    (station (vise vB) (part ?p&:(neq ?p nil)))
    (part (id ?p) (state DONE))
    (not (do))
    =>
    (assert (do (action extract))))

(defrule load-semi-g1
    (declare (salience 5))
    (arm (state IDLE) (g1 ?g&:(neq ?g nil)) (g2 ?))
    (station (vise vB) (part nil))
    (part (id ?g) (state SEMI))
    (not (do))
    =>
    (assert (do (action load_semi))))

(defrule load-semi-g2
    (declare (salience 5))
    (arm (state IDLE) (g1 ?) (g2 ?g&:(neq ?g nil)))
    (station (vise vB) (part nil))
    (part (id ?g) (state SEMI))
    (not (do))
    =>
    (assert (do (action load_semi))))

(defrule output-g1
    (arm (state IDLE) (g1 ?g&:(neq ?g nil)) (g2 ?))
    (part (id ?g) (state DONE))
    (not (do))
    =>
    (assert (do (action output))))

(defrule output-g2
    (arm (state IDLE) (g1 ?) (g2 ?g&:(neq ?g nil)))
    (part (id ?g) (state DONE))
    (not (do))
    =>
    (assert (do (action output))))

(defrule return-vise-source
    (arm (state IDLE) (g1 ?) (g2 ?))
    (station (vise ?v&:(neq ?v nil)) (part nil))
    (source (count ?n&:(> ?n 0)))
    (not (do))
    =>
    (assert (do (action return_vise))))

(defrule return-vise-empty-bay
    (arm (state IDLE) (g1 ?) (g2 ?))
    (station (vise ?v&:(neq ?v nil)) (part nil))
    (cnc (bay1 ?b1) (bay2 ?b2))
    (test (or (eq ?b1 nil) (eq ?b2 nil)))
    (not (do))
    =>
    (assert (do (action return_vise))))
