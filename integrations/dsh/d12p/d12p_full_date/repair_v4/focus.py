"""Independent variant of marginal retrieval. No generator or learned weights."""
import numpy as np

from .verified import Marginal


class Related(Marginal):
    """Give a turn credit for sharing information with a focus beyond repeating the query."""

    def __init__(self,ctx,view,ranking,state):
        super().__init__(ctx,view,ranking,state)
        available=[n for n in ranking if n not in self.start and n not in self.hard and
                   n not in set(ctx.get("clock_blocked",()))]
        self.adjustments={n:0. for n in ranking}
        if available and self.focus:
            # A raw match to the question is counted once. Only the component
            # orthogonal to the question can add a second reason for selection.
            docs=np.stack([self.values[n] for n in available])
            anchors=sorted(self.focus)
            focus=np.stack([self.values[n] for n in anchors])
            overlap=np.einsum("ij,kj->ik",docs,focus,optimize=False)
            direct=np.array([self.scores[n] for n in available])
            anchor_values=np.array([self.scores[n] for n in anchors])
            residual=np.max(overlap-np.outer(direct,anchor_values),axis=1)
            for n,bonus in zip(available,residual,strict=True):
                self.adjustments[n]=max(0.,float(bonus))
        self.order=sorted(ranking,key=lambda n:(-(self.scores[n]+self.adjustments[n]),-n))

    def assess(self,n,chosen):
        if n in self.hard:
            return "identity_conflict",{}
        direct=self.scores[n]
        bonus=self.adjustments[n]
        priority=direct+bonus
        if priority<self.floor:
            return "below_band",{}
        existing=self.start.union(chosen)
        overlap={k:float(np.dot(self.values[n],self.values[k])) for k in existing}
        covered=max([0.]+[max(0.,self.scores[k])*max(0.,overlap[k]) for k in existing])
        marginal=direct-covered
        gain=direct-self.peak
        metrics=dict(gain=gain,focus_residual=bonus,adjusted=priority,marginal=marginal,
                     represented=covered)
        if max([0.]+list(overlap.values()))>.985:
            return "near_duplicate",metrics
        if marginal<=.10*direct:
            return "little_new_direction",metrics
        if gain>0:
            return "stronger_query_match",metrics
        if bonus>0 and priority>self.peak:
            return "focus_support",metrics
        return "weak_increment",metrics
