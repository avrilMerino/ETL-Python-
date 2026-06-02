import pandas as pd
import numpy as np
import os
import sys
import logging
from sqlalchemy import create_engine, text
from datetime import datetime
import shutil
import glob



#-------------------------------------------
# Fase 1:  Configuración de logs y entorno |
#-------------------------------------------

os.makedirs('Logs', exist_ok=True) #creo la carpeta logs y me aseguro de que si existe no me de fallo con "exist_ok=True"
ruta_logs = 'Logs/etl_process.log' 

logging.basicConfig( 
    filename=ruta_logs,
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s', #los logs incluyen fecha, hora y nivel de severidad
    filemode='w', 
    force=True,
    encoding='utf-8' 
)
logging.info("Prueba log- todo funcionando") 


 
#--------------------------------
# Conexión con la base de datos |
#--------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))  

os.makedirs(os.path.join(BASE_DIR, 'Logs'), exist_ok=True) 

SERVER = 'EM2026009007'
DATABASE = 'VentasDB' 
DRIVER = 'ODBC Driver 17 for SQL Server'

conn_str = f'mssql+pyodbc://{SERVER}/{DATABASE}?driver={DRIVER}&trusted_connection=yes' 

try:
    engine = create_engine(conn_str) 
    df_catalogo = pd.read_sql("SELECT * FROM Maestro_Productos" ,engine) 
    
    if df_catalogo.empty: 
        logging.critical("La tabla Maestro_Productos está vacía")
        sys.exit()
        
    logging.info(f"Conexión con la base de datos hecha. Obtengo {len(df_catalogo)} filas") 

except Exception as e: 
    logging.critical(f"Error no se encuentra la tabla{e}")
    sys.exit() 

 
 

#-----------------------------------
# Fase 2: Extracción e Integración | 
#-----------------------------------


try:
    # Ajustado según tu captura de pantalla: Carpeta "Inputs" y archivos directos
    logging.info("Inicio de la Fase 2: Extracción e Integración")
    
    ruta_csvs = os.path.join(BASE_DIR, 'Inputs', '*.csv')
    archivos_csv = glob.glob(ruta_csvs)

    lista_dataframes = []
    logging.info(f"Hay {len(archivos_csv)} archivos de Inputs para procesar")

    for archivo in archivos_csv:
        logging.info(f"Extrayendo el fichero {archivo}")  

        nombre_base = os.path.basename(archivo)  
        fecha_auditoria = nombre_base.replace('.csv', '') 

        df_auxiliar = pd.read_csv(archivo) 
        df_auxiliar['Audit_Date'] = fecha_auditoria 

        lista_dataframes.append(df_auxiliar)
        logging.info(f"Fichero {nombre_base} leido y filas: {len(df_auxiliar)}") 

    if len(lista_dataframes) > 0: #compruebo que el dataframe tenga datos, porque si es nulo da fallo em el método
        df_masivo = pd.concat(lista_dataframes, ignore_index=True) 
        logging.info(f"Todo correcto: ventas totales: {len(df_masivo)} filas. Catálogo: {len(df_catalogo)} filas")
    else:
        logging.error("No se encontraron archivos cvs en la carpeta inputs")

except Exception as e: 
    logging.error(f"Error critico durante la extracción de los ficheros: {e}")




#------------------------------------
# Fase 3: Transformación y Limpieza |
#------------------------------------

logging.info("Inicio de la Fase 3: Transformación y Limpieza") 

try:
    # 1. Separar lso datos entre Ventas_Validas y Ventas_Invalidas
    filas_con_nulos = df_masivo.isnull().any(axis=1) 
    
    # Busco duplicados 
    filas_duplicadas = df_masivo.duplicated(subset=['Sale_ID'], keep=False)     #keep=False para que todos los repetidos cuenten como duplicados

    # tabla Inválidos que tienen nulos O duplicados
    df_ventas_invalidas = df_masivo[filas_con_nulos | filas_duplicadas].copy()  

    # tabla Válidos que NO tienen nulos Y NO tienen duplicados
    df_ventas_validas = df_masivo[~(filas_con_nulos | filas_duplicadas)].copy() 


    # 2.VENTAS INVÁLIDAS
    # como el enunciado me pide la columna 'Reason' lo resuelvo mediante un bucle 
    def asignar_motivo(fila):
        if fila.isnull().any():  
            return 'N'
        else:
            return 'D' 

    df_ventas_invalidas['Reason'] = df_ventas_invalidas.apply(asignar_motivo, axis=1) 


    # 3.VENTAS VÁLIDAS 
    
    # IDs:
    df_ventas_validas['Sale_ID'] = df_ventas_validas['Sale_ID'].str.upper() 


    # Fechas:
    df_ventas_validas['Date'] = pd.to_datetime(df_ventas_validas['Date'], errors='coerce', dayfirst=True )#para que no  me salgan warnings por no tener formato americano
    df_ventas_validas['Audit_Date'] = pd.to_datetime(df_ventas_validas['Audit_Date'], errors='coerce', dayfirst=True)


    # Moneda
    solo_euro = df_ventas_validas['Amount'].astype(str).str.contains('EUR') 
        # limpio los simbolos USD y EUR y lo paso a número
    df_ventas_validas['Amount'] = df_ventas_validas['Amount'].astype(str).str.replace('EUR', '').str.replace('USD', '').str.strip()
    df_ventas_validas['Amount']= pd.to_numeric(df_ventas_validas['Amount'])
        # convierto a $ los que eran € 
        # con .loc marco que las filas de euro cambian de columna a Amount
    df_ventas_validas.loc[solo_euro, 'Amount'] = df_ventas_validas.loc[solo_euro, 'Amount'] * 1.12


    # Uso de NumPy:
    df_ventas_validas['Tipo_Venta'] = np.where(df_ventas_validas['Amount'] > 500, 'VIP', 'Estándar')



    logging.info(f"Fase 3 realizada sin fallos => Válidos: {len(df_ventas_validas)} | Inválidos: {len(df_ventas_invalidas)}")

except Exception as e:
    logging.error(f"Error durante la fase 3: transformación de datos: {e}")




#--------------------------------
# Fase 4: Ingeniería Relacional |
#--------------------------------

try:
    logging.info("Inicio de la Fase 4: Ingeniería Relacional")

    # 1º Merge entre Ventas Válidas y el DataFrame de Productos
    df_ventas_final = pd.merge(
        df_ventas_validas,  
        df_catalogo, 
        left_on='Product', 
        right_on='Product_ID',  
        how='left',
        indicator='_Merge' #creo la columna _Merge
    )


    # 2º Detectar huerfanos
    huerfanos = df_ventas_final[df_ventas_final['_Merge'] == 'left_only']   #si en _Mrge sale left_only significa que no encontró la pareja en el catálogo

    if len(huerfanos) > 0:
        logging.warning(f"Se han detectado {len(huerfanos)} ventas con productos no existentes en el mastro") 


    # 3º Rellenar nulos en Categoria
    # El enunciado pide que si no hay categoría, pongamos "Desconocido"
    df_ventas_final['Categoria'] = df_ventas_final['Categoria'].fillna("Desconocido") 
   
    # Como Product y Product_ID son lo mismo elimino los duplicados
    if 'Product_ID' in df_ventas_final.columns: 
        df_ventas_final = df_ventas_final.drop(columns=['Product_ID']) 


    logging.info(f"Fase 4 realizada sin fallos, con {len(df_ventas_final)} filas tras wl cruce")

except Exception as e:
    logging.error(f"Error durante la fase 4: Ingenieria Relacional")




#-------------------------------
# Fase 5: Agrupación Analítica |
#-------------------------------

try:
    logging.info("Inicio de la Fase 5: Agrupación Analítica") 

    # 1º creo una copia del dataframe original y extraigo el mes
    df_analisis = df_ventas_final.copy()
    
    #extraigo el mes en formato MM/YYYY como exige el enunciado
    df_analisis['Mes'] = df_analisis['Date'].dt.strftime('%m/%Y')  

    # 2º cálculo de métricas
        # primero agrupo por mes y categoría y luego agrupo las funciones a la columna Amount y Sale_ID
    Ventas_Mes_Categoria = df_analisis.groupby(['Mes', 'Categoria']).agg( 
        Suma_Total=('Amount', 'sum'),
        Promedio=('Amount', 'mean'), 
        Total_Transacciones=('Sale_ID', 'count') 
    ).reset_index() # Reseteamos el índice para que Mes y Categoría vuelvan a ser columnas

    logging.info(f"Fase 5 realizada sin fallos, con {len(Ventas_Mes_Categoria)} filas generadas")  

except Exception as e:
    logging.error(f"Error durante la frase 5 : {e}")




#------------------------------
# Fase 6: Carga y Exportación |
#------------------------------


try:
    logging.info("Inicio de la Fase 6: Carga y Exportación")

    #1º Creo la carpeta 'Resultados' 
    ruta_resultados = os.path.join(BASE_DIR, 'Resultados')

    if not os.path.exists(ruta_resultados):
        os.makedirs(ruta_resultados)
        logging.info("Carpeta 'Resultados' creada dinámicamente")

    # exporto los dfs a CSV 
    df_ventas_validas.to_csv(os.path.join(ruta_resultados, 'Ventas_Validas.csv'), index=False)
    df_ventas_invalidas.to_csv(os.path.join(ruta_resultados, 'Ventas_Invalidas.csv'), index=False)
    Ventas_Mes_Categoria.to_csv(os.path.join(ruta_resultados, 'Ventas_Mes_Categoria.csv'), index=False)
    
    logging.info("Archivos CSV exportados correctamente a la carpeta Resultados")


    # 2º Cargo en SQL Server
    Ventas_Mes_Categoria.to_sql(
        name='Ventas_Mes_Categoria', 
        con=engine, 
        if_exists='replace',  #si ya existe, lo reemplazo
        index=False,  
        chunksize=100 #lotes de 100 
    )


    logging.info("Carga de los datos en SQL Server terminada con éxito") 
    logging.info("ETL TERMINADA")

except Exception as e:
    logging.error(f"Error durante la fase 6: {e}")


