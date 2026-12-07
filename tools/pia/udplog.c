// Logs UDP payloads sent and received by the process. INKWELL_UDPLOG=<file>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <stdio.h>
#include <stdlib.h>
#include <pthread.h>
#include <sys/time.h>
#define DYLD_INTERPOSE(_replacement,_replacee) \
  __attribute__((used)) static struct{ const void* replacement; const void* replacee; } _interpose_##_replacee \
  __attribute__ ((section ("__DATA,__interpose"))) = { (const void*)(unsigned long)&_replacement, (const void*)(unsigned long)&_replacee };
static FILE *out; static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static int is_udp(int fd){ int t=0; socklen_t l=sizeof t; return getsockopt(fd,SOL_SOCKET,SO_TYPE,&t,&l)==0 && t==SOCK_DGRAM; }
static void logp(char dir, int fd, const struct sockaddr *peer, const void *buf, long n){
  if(n<=0 || !is_udp(fd)) return;
  pthread_mutex_lock(&mu);
  if(!out){ const char*f=getenv("INKWELL_UDPLOG"); if(!f){pthread_mutex_unlock(&mu);return;} out=fopen(f,"a"); }
  if(out){
    struct sockaddr_in me; socklen_t ml=sizeof me; int lp=0; if(getsockname(fd,(struct sockaddr*)&me,&ml)==0) lp=ntohs(me.sin_port);
    char ps[64]="?"; if(peer && peer->sa_family==AF_INET){ const struct sockaddr_in*p=(const void*)peer; snprintf(ps,sizeof ps,"%s:%d",inet_ntoa(p->sin_addr),ntohs(p->sin_port)); }
    struct timeval tv; gettimeofday(&tv,0);
    fprintf(out,"%ld.%06d %c %d %s %ld ",(long)tv.tv_sec,(int)tv.tv_usec,dir,lp,ps,n);
    for(long i=0;i<n;i++) fprintf(out,"%02x",((const unsigned char*)buf)[i]);
    fputc('\n',out); fflush(out);
  }
  pthread_mutex_unlock(&mu);
}
static ssize_t my_sendto(int fd,const void*b,size_t n,int fl,const struct sockaddr*a,socklen_t al){
  struct sockaddr_in fix;
  // Cemu on macOS reports 192.168.0.100 as the console's LAN address: deliver those to this machine.
  if(a && a->sa_family==AF_INET && getenv("INKWELL_UDP_LOOPBACK100")){ const struct sockaddr_in*p=(const void*)a; if(p->sin_addr.s_addr==inet_addr("192.168.0.100")){ fix=*p; fix.sin_addr.s_addr=inet_addr("127.0.0.1"); a=(const struct sockaddr*)&fix; } }
  ssize_t r=sendto(fd,b,n,fl,a,al); if(r>0) logp('S',fd,a,b,r); return r; }
static ssize_t my_recvfrom(int fd,void*b,size_t n,int fl,struct sockaddr*a,socklen_t*al){
  struct sockaddr_storage ss; socklen_t sl=sizeof ss; struct sockaddr*pa=a?a:(struct sockaddr*)&ss; socklen_t*pl=al?al:&sl;
  ssize_t r=recvfrom(fd,b,n,fl,pa,pl); if(r>0 && !(fl&MSG_PEEK)) logp('R',fd,pa,b,r); return r; }
DYLD_INTERPOSE(my_sendto, sendto)
DYLD_INTERPOSE(my_recvfrom, recvfrom)
