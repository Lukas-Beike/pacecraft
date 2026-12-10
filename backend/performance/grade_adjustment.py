"""Grade-adjusted running speed from full-resolution streams (Minetti 2002).

Shared by the pace-at-heart-rate trend and the Pa:HR decoupling of the session
analysis (card M8). The grade of a sample is the stored grade stream, else the
altitude change over the next ``GRADE_SPAN_M`` metres of distance. No I/O.
"""

from __future__ import annotations

from typing import Final

# Validity range of the Minetti polynomial, as a fraction.
MAX_GRADE: Final = 0.45
# Minetti et al. 2002 (J Appl Physiol 93:1039, Fig. 2): net metabolic cost of
# running per unit distance, J/kg/m, as a 5th-order polynomial of the gradient
# (rise/run, -0.45 to +0.45); coefficients from i^5 down to the constant. The
# one copy for grade-adjusted pace (M8) and running energy (M11).
MINETTI_RUNNING: Final = (155.4, -30.4, -43.3, 46.3, 19.5, 3.6)
