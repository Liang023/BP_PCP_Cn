from typing import List
from model.a_graph import AuxiliaryGraph
from bpc.branching.branching_decision import BranchingDecision


"""
This module contains the PricingProblem class which represents a pricing problem in column generation.
The pricing problem is responsible for generating new columns (independent sets) with negative reduced cost.
It maintains the dual costs from the master problem and handles branching decisions.
"""

class PricingProblem:
    def __init__(self, auxiliary_graph: AuxiliaryGraph, name : str,dualcosts:List):
        self.auxiliary_graph = auxiliary_graph
        self.name = name
        self.dualcosts = dualcosts

        self.dual_pi = {}
        self.dual_lambda = {}
    
    def update_pricing_problem(self, dual_pi, dual_lambda):
        self.dual_pi = dual_pi
        self.dual_lambda = dual_lambda
        self.auxiliary_graph.update_weightf(dual_pi, dual_lambda)

    def branchingDecisionPerformed(self,branchingDecision:BranchingDecision):
        pass

    def __str__(self):
        return f"PricingProblem(name={self.name})"

    def __repr__(self):
        return f"PricingProblem(name={self.name})"
