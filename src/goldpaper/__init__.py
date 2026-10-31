"""goldpaper: a paper-trading research system for physical 24K gold in Karachi (PKR per tola).

Paper only: no module in this package can place an order, and none ever will in Phase 1.
Layers follow docs/ARCHITECTURE.md §1; the module map and owners are in docs/DEV.md.
"""

__version__ = "0.1.0"
RELEASE_TAG = "p1-dev"  # the installer stamps the reviewed git tag here at install time (PHASE1 Install and updates)
