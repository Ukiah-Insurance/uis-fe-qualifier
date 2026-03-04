MAX_RETRY_REACHED = "MAX_RETRY_REACHED"

def check_retry(userdata, field_name: str, max_retries: int = 2) -> bool:
    """
    Returns True if retry limit reached and we should move on.
    Returns False if we should retry once more.
    """
    if userdata.retry_field != field_name:
        userdata.retry_field = field_name
        userdata.retry_count = 0

    userdata.retry_count += 1

    if userdata.retry_count >= max_retries:
        userdata.retry_count = 0
        userdata.retry_field = None
        return True  # GIVE UP

    return False  # RETRY
