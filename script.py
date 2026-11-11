import random
from openpyxl import load_workbook
wb = load_workbook(r"C:\Users\Chris\PyCharmMiscProject\test.xlsx")
ws = wb.active
tried_names = set()
first_names = ["Ion", "Maria", "Andrei", "Elena", "Radu", "Diana", "Gheorghe", "Ana"]
last_names = ["Popescu", "Ionescu", "Dumitrescu", "Radu", "Popa", "Stoica", "Constantin"]
max_nr_proiecte = 25
max_nr_absente = 100
for i in range(2, 17):
    name = f"{random.choice(last_names)} {random.choice(first_names)}"
    while name in tried_names:
        name = f"{random.choice(last_names)} {random.choice(first_names)}"
    tried_names.add(name)
    ws.cell(row = i, column = 2).value = name
    ws.cell(row = i, column = 3).value = round(random.uniform(1, 10), 1)
    ws.cell(row = i, column = 4).value = random.randint(0, max_nr_proiecte)
    ws.cell(row = i, column = 5).value = random.randint(0, max_nr_absente)
    ws.cell(row = i, column = 6).value = random.randint(0, max_nr_absente)
wb.save("test.xlsx")