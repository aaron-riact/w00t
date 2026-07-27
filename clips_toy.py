import clips

env = clips.Environment()

# 1. Define the Token template
env.build("""
(deftemplate place
   (slot name (type SYMBOL))
   (slot tokens (type INTEGER)))
""")

# 2. Define the Transition Rule (P1 + P2 -> P3)
# It matches P1 and P2 with >= 1 token, updates them, and increases P3.
env.build("""
(defrule transition-1
   ?p1 <- (place (name P1) (tokens ?t1 & :((>= ?t1 1))))
   ?p2 <- (place (name P2) (tokens ?t2 & :((>= ?t2 1))))
   ?p3 <- (place (name P3) (tokens ?t3))
   =>
   (modify ?p1 (tokens (- ?t1 1)))
   (modify ?p2 (tokens (- ?t2 1)))
   (modify ?p3 (tokens (+ ?t3 1)))
   (printout t "Transition fired! Consumed P1, P2. Produced P3." crlf))
""")

# 3. Initialize the Petri Net State
env.assert_string("(place (name P1) (tokens 2))")
env.assert_string("(place (name P2) (tokens 1))")
env.assert_string("(place (name P3) (tokens 0))")

# 4. Fire the Simulation
print("Initial firing:")
env.run()

# 5. Check the final token marks
for fact in env.facts():
    if fact.template.name == "place":
        print(f"Place {fact['name']}: {fact['tokens']} tokens")

