class OrdinaryPlacementFailure(ValueError):
    """A bounded ordinary placement failure, not a global infeasibility claim."""
    def __init__(self, target):
        self.target = target
        super().__init__('no bounded legal vacancy or row packing for ' + target)
