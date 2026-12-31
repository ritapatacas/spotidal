RED = "\033[91m"
GREEN = "\033[38;5;70m"
ORANGE = "\033[38;5;208m"
GREY = "\033[38;5;102m"
RESET = "\033[0m"


class Text:
    @staticmethod
    def log(text):
        return f"{GREEN}> {RESET}{text}"

    @staticmethod
    def busy(text):
        return f"{GREEN}..{GREY}{text}{RESET}"

    @staticmethod
    def grey(text):
        return f"{GREY}{text}{RESET}"

    @staticmethod
    def warning(text):
        return f"{ORANGE}! {RESET}{text}"

    @staticmethod
    def error(text):
        return f"{RED}! {RESET}{text}"
