from core.context import is_soft_test


def confirm(message: str):
    """Display a human-facing instruction (underlined steps in the procedure
    doc) and block until the user confirms it has been done."""
    if is_soft_test():
        print(f"\n[SOFT TEST] Skipping action: {message}")
        return
    input(f"\n>>> ACTION REQUIRED: {message}\n>>> Press Enter when complete...")


def pause_for_user(message: str = "Pausing for user input."):
    if is_soft_test():
        print(f"\n[SOFT TEST] Skipping pause: {message}")
        return
    input(f"\n>>> {message}\n>>> Press Enter to continue...")


def ask_yes_no(question: str) -> bool:
    if is_soft_test():
        print(f"\n[SOFT TEST] Auto-answering 'yes': {question}")
        return True
    while True:
        resp = input(f"{question} [y/n]: ").strip().lower()
        if resp in ("y", "yes"):
            return True
        if resp in ("n", "no"):
            return False
