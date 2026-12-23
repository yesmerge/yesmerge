1. The goal.
   - Find what the human who owns the project needs from the path.
   - Find where the project wrote the goal down.
   - Say what evidence shows the need.
2. The parties. Name who acts on the path and whom the path affects, such as the human, the agents' sessions, the scheduled jobs and the people who use the project.
3. The assumptions.
   - List at least six assumptions that the present design of the path makes about the problem, the requirements and the mechanism.
   - For each assumption, write the opposite and a middle position, each with a fact or an outside system that supports it.
   - Write "none" in place of a position that no fact and no outside system supports.
4. Outside systems. Name at least three outside systems or practices that reach the same goal another way, such as a message queue in place of a polling loop.
5. Designs.
   - Write the present design and a design that removes the path. Write also one new design for each mechanism that a fact or an outside system supports, such as the message queue of step 4, up to three new designs. Give each design a different mechanism.
   - Describe the present design as fairly as the new designs, because the present design may be the best one.
   - Say so in the report when you find fewer than two such mechanisms.
   - For each design, give:
     - how the design works, in at most five sentences
     - which written requirements and which written decisions of the human the design keeps, and which it drops
     - its estimated size in source lines
     - its main risk
     - whether one pull request can carry the design or the design needs several pull requests
     - the evidence that supports the design
