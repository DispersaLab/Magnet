# Miscellaneous utility functions
import asyncio
import logging
import numpy as np
from usagi.utils.config import settings

logger = logging.getLogger(__name__)

# Read the seed from settings and set it
rng = np.random.default_rng(settings.SEED_DELAY)

# Generate random delays based on log-normal distribution
async def fake_delay_if_needed():
    """If delay is enabled in settings, add a random delay to simulate latency."""
    if settings.ADD_DELAY:
        # Read the desired mean delay from settings
        desired_mean = settings.MEAN_DELAY

        # We model our delay as a log-normal distribution
        sigma = settings.SIGMA_DELAY
        
        mu = np.log(desired_mean) - (sigma**2) / 2

        # Generate a random sample (in ms)
        sample = rng.lognormal(mean=mu, sigma=sigma)  
        logger.info(f"Adding a fake delay of {sample:.2f} ms")

        await asyncio.sleep(sample / 1000.00)  

